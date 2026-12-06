"""Install and uninstall with a ledger, so uninstall restores prior bytes.

Every path the kit touches is recorded before the write: its prior bytes,
or that it was absent, plus a hash of what the kit wrote. Uninstall
walks the ledger backwards. A file still holding the kit's bytes gets its
prior bytes back exactly. A file the user edited after install is never
overwritten: settings.json gets the kit's hook entries removed surgically and
is reported as not byte-exact; any other edited file is left in place and
reported. A directory still holding files the kit did not write stays too, so
uninstall never deletes a user's notes.
"""
import base64
import difflib
import hashlib
import json
import os
import stat

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = "power-kit"

DEFAULT_VAULT = "~/claude-memory"
GATE_FILES = [("state", f"hooks/{name}", f"hooks/{name}") for name in ("bash_gate.py", "kit_lock.py", "shellparse.py")]

# files: (root, destination, source). Roots: "state" is <claude home>/power-kit,
# "home" is the claude home, "vault" is the memory vault. A source ending in
# .tmpl has {{STATE}}, {{VAULT}} and {{PROTECT}} (a JSON list) filled in. A
# "home" file that already exists is a conflict (the kit never takes over a
# user's skill); a "vault" file that already exists is kept as it is.
COMPONENTS = {
    "guard-rm": {
        "about": "stops Claude from rm -rf on your home, system folders or folders you name",
        "files": [("state", "hooks/guard_rm.py", "hooks/guard_rm.py"),
                  ("state", "guard.json", "hooks/guard.json.tmpl")],
        "bash": True,
    },
    "guard-push": {
        "about": "stops a git add, commit or push that carries a likely secret, and a force push to main",
        "files": [("state", "hooks/guard_push.py", "hooks/guard_push.py")],
        "bash": True,
    },
    "ask-first": {
        "about": "asks for your yes before a deploy, a publish, a push to main or a destructive database change",
        "files": [("state", "hooks/ask_first.py", "hooks/ask_first.py"),
                  ("state", "hooks/guard_push.py", "hooks/guard_push.py")],
        "bash": True,
    },
    "undo": {
        "about": "copies files before Claude deletes or overwrites them; power-kit undo restore brings them back",
        "files": [("state", "hooks/undo.py", "hooks/undo.py"),
                  ("state", "hooks/treesnap.py", "hooks/treesnap.py")],
        "bash": True,
    },
    "undo-projects": {
        "about": ("inside a git repo, snapshots the project before and after each command that may write, so undo "
                  "also covers sed -i, find -delete and scripts; costs about 0.1 s per such command"),
        "files": [("state", "hooks/undo.py", "hooks/undo.py"),
                  ("state", "hooks/treesnap.py", "hooks/treesnap.py"),
                  ("state", "hooks/undo_after.py", "hooks/undo_after.py")],
        "hooks": [("PostToolUse", "Bash", "hooks/undo_after.py"),
                  ("PostToolUseFailure", "Bash", "hooks/undo_after.py")],
        "bash": True,
    },
    "memory": {
        "about": "a notes vault Claude reads at session start and searches on each prompt",
        "files": [("state", "hooks/memory.py", "hooks/memory.py"),
                  ("state", "memory.json", "memory/memory.json.tmpl"),
                  ("home", "skills/memory-recall/SKILL.md", "memory/recall-skill.md.tmpl"),
                  ("home", "skills/memory-checkpoint/SKILL.md", "memory/checkpoint-skill.md.tmpl"),
                  ("vault", "MEMORY.md", "memory/MEMORY.md")],
        "hooks": [("SessionStart", None, "hooks/memory.py"),
                  ("UserPromptSubmit", None, "hooks/memory.py")],
    },
}


class KitError(Exception):
    pass


def default_home():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def hook_command(home, rel):
    # -B: a bytecode cache in the kit folder would keep uninstall from removing it
    return f'python3 -B "{os.path.join(home, STATE, rel)}"'


def bash_gate_command(home, components):
    """One Bash hook for every installed piece that checks Bash calls."""
    pieces = sorted(n for n in components if COMPONENTS[n].get("bash"))
    return hook_command(home, "hooks/bash_gate.py") + " " + " ".join(pieces) if pieces else None


def is_kit_hook(home, entry):
    marker = os.path.join(home, STATE) + os.sep
    return any(marker in h.get("command", "") for h in entry.get("hooks", []))


def merged_settings(home, before, components):
    try:
        settings = json.loads(before) if before else {}
    except ValueError as e:
        raise KitError(f"settings.json is not valid JSON ({e}); fix it first, nothing was changed")
    if not isinstance(settings, dict):
        raise KitError("settings.json is not a JSON object; nothing was changed")
    hooks = settings.setdefault("hooks", {})
    deny = settings.setdefault("permissions", {}).setdefault("deny", [])
    kit = os.path.join(home, STATE)
    deny += [r for r in (f"Edit(/{kit}/**)", f"Write(/{kit}/**)") if r not in deny]
    gate = bash_gate_command(home, components)
    if gate:
        hooks.setdefault("PreToolUse", []).append(
            {"matcher": "Bash", "hooks": [{"type": "command", "command": gate}]})
    for name in components:
        for event, matcher, rel in COMPONENTS[name].get("hooks", []):
            entry = {"hooks": [{"type": "command", "command": hook_command(home, rel)}]}
            if matcher:
                entry = {"matcher": matcher, **entry}
            hooks.setdefault(event, []).append(entry)
    return (json.dumps(settings, indent=2) + "\n").encode()


def strip_kit_settings(home, data):
    settings = json.loads(data)
    hooks = settings.get("hooks", {})
    for event in list(hooks):
        hooks[event] = [e for e in hooks[event] if not is_kit_hook(home, e)]
        if not hooks[event]:
            del hooks[event]
    if not hooks:
        settings.pop("hooks", None)
    marker = os.path.join(home, STATE) + os.sep
    perms = settings.get("permissions", {})
    if "deny" in perms:
        perms["deny"] = [r for r in perms["deny"] if marker not in r]
        if not perms["deny"]:
            del perms["deny"]
    if "permissions" in settings and not perms:
        del settings["permissions"]
    return (json.dumps(settings, indent=2) + "\n").encode()


def resolve_protect(protect):
    return [os.path.abspath(os.path.expanduser(p)) for p in protect or ()]


def resolve_vault(vault):
    return os.path.abspath(os.path.expanduser(vault or DEFAULT_VAULT))


def plan(home, components, vault=None, protect=(), keep=(), preflight=False):
    """Return the ordered list of (kind, path, after_bytes) the install would do.
    Paths in keep are files the user edited after an earlier install: left as
    they are, never a conflict. preflight checks a reinstall before anything is
    removed."""
    unknown = set(components) - set(COMPONENTS)
    if unknown:
        raise KitError(f"unknown component(s): {', '.join(sorted(unknown))}")
    if os.path.exists(os.path.join(home, STATE)) and not preflight:
        raise KitError("power-kit is already installed here; run uninstall first")
    owned = {e["path"] for e in load_ledger(home)["entries"]} if preflight else set()
    vault = resolve_vault(vault)
    roots = {"state": os.path.join(home, STATE), "home": home, "vault": vault}
    files = {}
    for name in components:
        for root, dest, src in COMPONENTS[name]["files"] + (GATE_FILES if COMPONENTS[name].get("bash") else []):
            files[os.path.join(roots[root], dest)] = (root, src)
    files = {p: v for p, v in files.items() if p not in keep}
    conflicts = [p for p, (root, _) in files.items()
                 if root == "home" and os.path.lexists(p) and p not in owned]
    if conflicts:
        raise KitError("these already exist and the kit will not take them over: "
                       + ", ".join(conflicts) + "; nothing was changed")
    files = {p: v for p, v in files.items() if not (v[0] == "vault" and os.path.lexists(p))}
    dirs = {home, roots["state"]}
    for p in files:
        d = os.path.dirname(p)
        while not os.path.isdir(d) and d not in dirs:
            dirs.add(d)
            d = os.path.dirname(d)
    state = roots["state"]
    first = lambda d: (not (state + os.sep).startswith(d.rstrip(os.sep) + os.sep), d.count(os.sep), d)
    ops = [("dir", d, None) for d in sorted(dirs, key=first) if not os.path.isdir(d)]
    for path, (root, src) in files.items():
        with open(os.path.join(REPO, src), "rb") as f:
            data = f.read()
        if src.endswith(".tmpl"):
            data = (data.replace(b"{{STATE}}", roots["state"].encode())
                        .replace(b"{{VAULT}}", vault.encode())
                        .replace(b"{{PROTECT}}", json.dumps(resolve_protect(protect)).encode()))
        ops.append(("file", path, data))
    settings = os.path.join(home, "settings.json")
    before = read(settings)
    ops.append(("file", settings, merged_settings(home, before, components)))
    return ops


def render(ops):
    lines = []
    for kind, path, after in ops:
        if kind == "dir":
            lines.append(f"create directory {path}")
            continue
        before = read(path)
        if before is None:
            lines.append(f"create file {path} ({len(after)} bytes)")
        else:
            lines.append(f"change file {path}:")
            lines.extend(difflib.unified_diff(
                before.decode(errors="replace").splitlines(),
                after.decode(errors="replace").splitlines(),
                "before", "after", lineterm=""))
    return "\n".join(lines)


make_dir = os.makedirs


def atomic_write(path, data, mode):
    """Write beside the target and swap it in, so a crash never leaves half a file.
    A symlink stays a link: the write lands on the file it points to."""
    path = os.path.realpath(path)
    tmp = path + ".power-kit-tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def default_mode(path):
    umask = os.umask(0)
    os.umask(umask)
    return (0o755 if path.endswith(".py") else 0o666) & ~umask


def save_ledger(home, ledger):
    """The ledger holds the user's prior settings bytes, so it is private."""
    atomic_write(os.path.join(home, STATE, "ledger.json"), json.dumps(ledger, indent=2).encode(), 0o600)


def install(home, components, vault=None, protect=(), keep=()):
    """Each ledger entry is saved before the write it describes, so a crash at
    any point leaves a ledger uninstall can finish from."""
    ops = plan(home, components, vault, protect, keep)
    state = os.path.join(home, STATE)
    ledger = {"components": list(components), "vault": resolve_vault(vault),
              "protect": resolve_protect(protect), "entries": []}
    for kind, path, after in ops:
        if kind == "dir":
            ledger["entries"].append({"kind": "dir", "path": path})
            make_dir(path)
            if os.path.isdir(state):
                save_ledger(home, ledger)
        else:
            before = read(path)
            ledger["entries"].append({
                "kind": "file", "path": path,
                "prior": None if before is None else base64.b64encode(before).decode(),
                "written": sha(after),
            })
            if os.path.isdir(state):
                save_ledger(home, ledger)
            atomic_write(path, after, stat.S_IMODE(os.stat(path).st_mode) if before is not None
                         else default_mode(path))
    return ledger


def reinstall(home, components, vault, protect):
    """enable/disable: check the new set can install before removing anything.
    Files the user edited since the last install stay theirs."""
    ledger = load_ledger(home)
    settings = os.path.join(home, "settings.json")
    edited = set()
    for e in ledger["entries"]:
        now = read(e["path"]) if e["kind"] == "file" else None
        if now is not None and e["path"] != settings and sha(now) != e["written"]:
            edited.add(e["path"])
    plan(home, components, vault, protect, keep=edited, preflight=True)
    report = uninstall(home)
    if components:
        install(home, components, vault, protect, keep=edited)
    return report


def load_ledger(home):
    path = os.path.join(home, STATE, "ledger.json")
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        raise KitError("power-kit is not installed here (no ledger found)")


def uninstall(home):
    """Undo the install. Returns a list of report lines; empty means byte-exact."""
    ledger = load_ledger(home)
    report = []
    settings = os.path.join(home, "settings.json")
    entries = list(reversed(ledger["entries"]))
    for e in (e for e in entries if e["kind"] == "file"):
        path = e["path"]
        now = read(path)
        prior = None if e["prior"] is None else base64.b64decode(e["prior"])
        if now == prior:
            continue  # the install stopped before this write
        if now is not None and sha(now) == e["written"]:
            if prior is None:
                os.remove(path)
            else:
                atomic_write(path, prior, stat.S_IMODE(os.stat(path).st_mode))
        elif now is None:
            report.append(f"{path} was already gone.")
        elif path == settings:
            atomic_write(path, strip_kit_settings(home, now), stat.S_IMODE(os.stat(path).st_mode))
            report.append(f"{path} changed after install. The kit removed its own hooks and "
                          "kept your edits, so this file is not byte-exact.")
        else:
            report.append(f"{path} changed after install, so the kit left it in place.")
    os.remove(os.path.join(home, STATE, "ledger.json"))
    for e in (e for e in entries if e["kind"] == "dir"):
        try:
            os.rmdir(e["path"])
        except FileNotFoundError:
            pass
        except OSError:
            report.append(f"{e['path']} holds files the kit did not write, so the kit left it in place.")
    return report
