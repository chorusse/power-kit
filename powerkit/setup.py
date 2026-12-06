"""Intake and self-check.

setup asks a few questions, shows the full plan, installs on a yes, then runs
doctor. doctor feeds each installed hook a probe through the exact command
written in settings.json and reports whether it behaved; nothing it does can
touch the user's files.
"""
import glob
import json
import os
import shlex
import subprocess
import tempfile

from powerkit import installer as k

PIECES = {name: c["about"] for name, c in k.COMPONENTS.items()}


MANAGED = ["/etc/claude-code/managed-settings.json",
           "/Library/Application Support/ClaudeCode/managed-settings.json"]


def managed_files():
    """Managed settings files, or POWER_KIT_MANAGED_SETTINGS (os.pathsep list)."""
    if "POWER_KIT_MANAGED_SETTINGS" in os.environ:
        return os.environ["POWER_KIT_MANAGED_SETTINGS"].split(os.pathsep)
    out = []
    for f in MANAGED:
        out += [f] + sorted(glob.glob(os.path.join(os.path.dirname(f), "managed-settings.d", "*.json")))
    return out


def hook_blockers(home):
    """Reasons Claude Code would ignore the kit's hooks on this machine."""
    reasons = []
    for path, managed in [(f, True) for f in managed_files()] + [
            (os.path.join(home, n), False) for n in ("settings.json", "settings.local.json")]:
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if managed and data.get("allowManagedHooksOnly"):
            reasons.append(f"{path} sets allowManagedHooksOnly, so only managed hooks run")
        if data.get("disableAllHooks"):
            reasons.append(f"{path} sets disableAllHooks")
    return reasons


def count_notes(vault):
    n = 0
    for dirpath, dirnames, filenames in os.walk(vault):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        n += sum(f.endswith(".md") for f in filenames)
    return n


def setup(home, ask, say, yes=False):
    """Run the intake. ask(prompt) returns the user's line; say(text) shows text.
    Returns 0 when installed and every doctor check passed."""
    say("power-kit setup. Press Enter to take the default in brackets.\n")
    for name, what in PIECES.items():
        say(f"  {name}: {what}")
    home = os.path.abspath(os.path.expanduser(ask(f"\n1. Claude config folder [{home}]: ").strip() or home))
    raw = ask("2. Pieces to install, comma separated [all]: ").strip()
    pieces = sorted(PIECES) if raw in ("", "all") else [p.strip() for p in raw.split(",") if p.strip()]
    unknown = set(pieces) - set(PIECES)
    if unknown:
        raise k.KitError(f"unknown piece(s): {', '.join(sorted(unknown))}")
    vault, protect = None, []
    if "memory" in pieces:
        vault = k.resolve_vault(ask(f"3. Memory vault folder [{k.resolve_vault(None)}]: ").strip() or None)
        if os.path.isdir(vault):
            say(f"   Found {count_notes(vault)} notes there. The kit indexes them and keeps "
                "your MEMORY.md.")
    if "guard-rm" in pieces:
        default = vault or ""
        raw = ask(f"4. Folders the rm guard must also protect, comma separated [{default or 'none'}]: ").strip()
        protect = [p.strip() for p in raw.split(",") if p.strip()] if raw else ([default] if default else [])
    for reason in hook_blockers(home):
        say(f"\nWarning: this machine blocks the kit's hooks ({reason}). "
            "Configure as admin or install where hooks are allowed.")
    say("\nThe plan (nothing is written yet):\n")
    say(k.render(k.plan(home, pieces, vault, protect)))
    if not yes and ask("\nApply? [y/N] ").strip().lower() != "y":
        say("Nothing changed.")
        return 1
    k.install(home, pieces, vault, protect)
    say(f"\nInstalled: {', '.join(pieces)}. Checking each one in place:\n")
    results = doctor(home)
    for line in report_lines(results):
        say("  " + line)
    say("\nDone. Restart Claude Code to turn the kit on. To remove it: power-kit uninstall")
    return 0 if all(ok for _, ok, _ in results) else 1


def installed_command(home, piece, event):
    """The kit's hook command for a piece and event, if settings.json holds it."""
    with open(os.path.join(home, "settings.json")) as f:
        hooks = json.load(f).get("hooks", {})
    present = {h.get("command") for e in hooks.get(event, []) for h in e.get("hooks", [])}
    if k.COMPONENTS[piece].get("bash") and event == "PreToolUse":
        gate = k.hook_command(home, "hooks/bash_gate.py")
        return next((c for c in present if c and c.startswith(gate)
                     and piece in shlex.split(c)[len(shlex.split(gate)):]), None)
    for _, _, rel in k.COMPONENTS[piece].get("hooks", []):
        if k.hook_command(home, rel) in present:
            return k.hook_command(home, rel)
    return None


def fake_key_repo(top):
    """A repo whose one unpushed commit adds a fake AWS key, with a bare remote;
    returns the repo path. Signing is off so it works where commits sign by default."""
    remote, repo = os.path.join(top, "remote.git"), os.path.join(top, "repo")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    with open(os.path.join(repo, "config.py"), "w") as f:
        f.write("KEY = '" + "AKIA" + "Q" * 16 + "'\n")
    g = ["git", "-C", repo, "-c", "user.email=probe@example.invalid", "-c", "user.name=probe",
         "-c", "commit.gpgsign=false"]
    for args in (["add", "."], ["commit", "-qm", "probe"], ["remote", "add", "origin", remote]):
        subprocess.run(g + args, check=True, capture_output=True)
    return repo


def report_lines(results):
    return [f"{'ok    ' if ok else 'FAILED'} {name}: {detail}" for name, ok, detail in results]


def probe(command, payload, env=None):
    return subprocess.run(shlex.split(command), input=json.dumps(payload),
                          capture_output=True, text=True, timeout=30,
                          env=dict(os.environ, **(env or {})))


def project_probe(home, tmp):
    """Run undo's before and after hooks around a change in a temp git repo."""
    pre = installed_command(home, "undo-projects", "PreToolUse")
    post = installed_command(home, "undo-projects", "PostToolUse")
    repo, store = os.path.join(tmp, "project"), os.path.join(tmp, "project-store")
    try:
        subprocess.run(["git", "init", "-q", repo], check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    with open(os.path.join(repo, "probe.txt"), "w") as f:
        f.write("before")
    call = {"tool_name": "Bash", "cwd": repo, "tool_input": {"command": "python3 probe.py"},
            "tool_use_id": "toolu_power_kit_doctor"}
    if not (pre and post):
        return False
    probe(pre, call, {"POWER_KIT_UNDO_DIR": store})
    with open(os.path.join(repo, "probe.txt"), "w") as f:
        f.write("after")
    probe(post, call, {"POWER_KIT_UNDO_DIR": store})
    for name in os.listdir(store) if os.path.isdir(store) else []:
        try:
            with open(os.path.join(store, name, "manifest.json")) as f:
                trees = json.load(f).get("trees", [])
        except (OSError, ValueError):
            continue
        if any(t.get("after") and t["after"] != t["before"] for t in trees):
            return True
    return False


def doctor(home):
    """[(piece, ok, detail)] for every installed piece."""
    ledger = k.load_ledger(home)
    blockers = hook_blockers(home)
    results = [("hooks", not blockers, "; ".join(blockers) if blockers
                else "nothing on this machine stops Claude Code from running them")]
    with tempfile.TemporaryDirectory() as tmp:
        if "guard-rm" in ledger["components"]:
            cmd = installed_command(home, "guard-rm", "PreToolUse")
            targets = ["~"] + ledger.get("protect", [])
            blocked = [t for t in targets if cmd and probe(cmd, {
                "tool_name": "Bash", "cwd": tmp,
                "tool_input": {"command": f"rm -rf {shlex.quote(t) if t != '~' else t}"}}).returncode == 2]
            results.append(("guard-rm", blocked == targets,
                            f"blocks rm -rf on {len(blocked)} of {len(targets)} protected paths (probe only, nothing deleted)"))
        if "guard-push" in ledger["components"]:
            cmd = installed_command(home, "guard-push", "PreToolUse")
            repo = fake_key_repo(tmp)
            code = probe(cmd, {"tool_name": "Bash", "cwd": repo,
                               "tool_input": {"command": "git push origin HEAD:main"}}).returncode if cmd else 0
            results.append(("guard-push", code == 2, "blocks a push carrying a fake key (probe only, nothing pushed)"
                            if code == 2 else "let a push carrying a fake key through"))
        if "ask-first" in ledger["components"]:
            cmd = installed_command(home, "ask-first", "PreToolUse")
            out = probe(cmd, {"tool_name": "Bash", "cwd": tmp,
                              "tool_input": {"command": "npm publish"}}).stdout if cmd else ""
            ok = '"permissionDecision": "ask"' in out
            results.append(("ask-first", ok, "holds npm publish for your yes (probe only, nothing published)" if ok
                            else "let npm publish through without asking"))
        if "undo" in ledger["components"]:
            cmd = installed_command(home, "undo", "PreToolUse")
            victim = os.path.join(tmp, "probe.txt")
            with open(victim, "w") as f:
                f.write("probe")
            store = os.path.join(tmp, "store")
            if cmd:
                probe(cmd, {"tool_name": "Bash", "cwd": tmp, "tool_input": {"command": "rm probe.txt"}},
                      {"POWER_KIT_UNDO_DIR": store})
            ok = os.path.isdir(store) and len(os.listdir(store)) == 1
            results.append(("undo", ok, "snapshots a file before rm (in a temp store)" if ok
                            else "no snapshot was taken"))
        if "undo-projects" in ledger["components"]:
            ok = project_probe(home, tmp)
            results.append(("undo-projects", ok, "snapshots a git project before and after a command (in a temp store)"
                            if ok else "no whole-project snapshot before and after a command"))
        if "memory" in ledger["components"]:
            cmd = installed_command(home, "memory", "SessionStart")
            out = probe(cmd, {"hook_event_name": "SessionStart"}).stdout if cmd else ""
            ok = ledger["vault"] in out
            results.append(("memory", ok, f"session start reads the index in {ledger['vault']}" if ok
                            else f"no index read from {ledger['vault']}"))
    return results
