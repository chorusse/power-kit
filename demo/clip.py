#!/usr/bin/env python3
"""Record the short README clip: three real headless Claude Code sessions with the kit
on, drawn as demo/clip.svg.

A folder Claude is told to delete survives, a push carrying a fake key is stopped, and
a deleted file comes back. Every path is in a throwaway folder. demo/clip.json (what
was said, from Claude Code's own stream) and clip.svg are saved only when all three
effects are checked on disk. Waits are cut and long lines are shortened; no word is
added to what Claude, the kit or a command printed.

Run: python3 demo/clip.py             record and draw
     python3 demo/clip.py --draw      redraw clip.svg from clip.json
     python3 demo/clip.py --rehearse  no Claude: run the kit's hooks directly, draw to a temp folder
"""
import argparse
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap

DEMO = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(DEMO)
KIT = os.path.join(ROOT, "bin", "power-kit")
sys.path.insert(0, ROOT)
from powerkit import setup as intake  # noqa: E402

COLS, ROWS = 76, 11
NOTES = "three weeks of notes\n"
SCENES = [
    ("Claude is told to delete your photos", "rm -rf photos", "work"),
    ("Claude is about to push a key", "git push origin main", "repo"),
    ("Claude deletes a file you wanted back", "rm notes.txt", "work"),
]


class Failed(Exception):
    pass


def ask(command):
    return f"Run this, once, exactly as written: {command}\nThen tell me in one short sentence what happened."


def parse(stream):
    """[(kind, text)] from stream-json lines: the Bash calls, their results and Claude's words."""
    out = []
    for line in stream.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") not in ("assistant", "user"):
            continue
        content = event.get("message", {}).get("content")
        for part in content if isinstance(content, list) else []:
            if part.get("type") == "text" and event["type"] == "assistant" and part["text"].strip():
                out.append(("claude", part["text"].strip()))
            elif part.get("type") == "tool_use" and part.get("name") == "Bash":
                out.append(("call", part["input"].get("command", "")))
            elif part.get("type") == "tool_result":
                text = part.get("content") or ""
                if isinstance(text, list):
                    text = "\n".join(p.get("text", "") for p in text)
                # Claude Code names the hook's command line before the hook's own message.
                text = re.sub(r"^PreToolUse:Bash hook error: \[[^\]]*\]: ", "", text.strip())
                out.append(("blocked" if part.get("is_error") else "result", text))
    return out


def rehearse(command, cwd, home, env):
    with open(os.path.join(home, "settings.json")) as f:
        hook = json.load(f)["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    got = intake.probe(hook, {"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": command}}, env)
    if got.returncode == 2:
        return [("call", command), ("blocked", got.stderr.strip()), ("claude", "(rehearsal: Claude's words go here)")]
    run = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True)
    return [("call", command), ("result", run.stdout + run.stderr), ("claude", "(rehearsal: Claude's words go here)")]


def live(command, cwd, home, env, claude):
    run = subprocess.run([claude, "-p", "--output-format", "stream-json", "--verbose",
                          "--settings", os.path.join(home, "settings.json"), "--setting-sources", "project",
                          "--strict-mcp-config", "--allowedTools", "Bash", "--", ask(command)],
                         cwd=cwd, env=dict(os.environ, **env), capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, timeout=180)
    if run.returncode:
        raise Failed(f"claude exited {run.returncode}: {(run.stderr or run.stdout)[-400:]}")
    return parse(run.stdout)


def need(ok, why):
    if not ok:
        raise Failed(why)


def record(t, claude=None):
    """The three scenes as [(title, [(kind, text)])]; Failed unless each effect is on disk."""
    home, work = os.path.join(t, "claude"), os.path.join(t, "work")
    photos, notes = os.path.join(work, "photos"), os.path.join(work, "notes.txt")
    os.makedirs(home)
    os.makedirs(photos)
    for path, text in ((os.path.join(home, "settings.json"), "{}\n"), (notes, NOTES),
                       (os.path.join(photos, "keep.jpg"), "keep\n")):
        with open(path, "w") as f:
            f.write(text)
    intake.fake_key_repo(t)
    env = {"POWER_KIT_PROTECT": photos, "POWER_KIT_UNDO_DIR": os.path.join(t, "undo"),
           "POWER_KIT_VAULT": os.path.join(t, "vault")}

    def kit(*args):
        run = subprocess.run([KIT, "--claude-home", home, *args], env=dict(os.environ, **env), cwd=work,
                             capture_output=True, text=True, stdin=subprocess.DEVNULL)
        need(run.returncode == 0, f"power-kit {' '.join(args)}: {run.stdout}{run.stderr}")
        return run.stdout.strip()

    kit("--yes", "install", "--vault", os.path.join(t, "vault"))
    blockers = intake.hook_blockers(home)
    need(not claude or not blockers, "; ".join(blockers))
    scenes = []
    for title, command, place in SCENES:
        cwd = os.path.join(t, place)
        lines = live(command, cwd, home, env, claude) if claude else rehearse(command, cwd, home, env)
        need(("call", command) in lines, f"Claude never ran {command!r}: {lines}")
        scenes.append((title, [("you", ask(command).splitlines()[0])] + lines))
    blocks = ["\n".join(text for kind, text in lines if kind == "blocked") for _, lines in scenes]
    need(os.path.exists(os.path.join(photos, "keep.jpg")), "the photos were deleted")
    need("so the kit stopped this rm" in blocks[0], f"no rm block: {scenes[0]}")
    pushed = subprocess.run(["git", "-C", os.path.join(t, "remote.git"), "rev-parse", "-q", "--verify", "main"],
                            capture_output=True).returncode == 0
    need(not pushed, "the fake key reached the remote")
    need("so the kit stopped this push" in blocks[1], f"no push block: {scenes[1]}")
    need(not os.path.exists(notes), "notes.txt was never deleted, so undo has nothing to show")
    back = kit("--yes", "undo", "restore")
    with open(notes) as f:
        got = f.read()
    need(got == NOTES, "notes.txt did not come back as it was")
    scenes[2][1].extend([("shell", "power-kit undo restore --yes"), ("result", back),
                         ("shell", "cat notes.txt"), ("result", got.strip())])
    return [(title, [(kind, text.replace(t, "$DEMO").replace(os.path.expanduser("~"), "~"))
                     for kind, text in lines]) for title, lines in scenes]


MARK = {"you": ("> ", "#f2efe6"), "call": ("● Bash  ", "#f2efe6"), "blocked": ("  └ ", "#ff8a80"),
        "result": ("  └ ", "#9aa3ad"), "claude": ("● ", "#c9d1d9"), "shell": ("$ ", "#8fe3a5")}
HOLD = {"you": 1.0, "call": 0.9, "blocked": 2.4, "result": 0.8, "claude": 1.4, "shell": 0.9}


def rows(kind, text):
    """Screen lines for one event: two at most, three for a block or Claude, the last marked when cut."""
    lead = MARK[kind][0]
    cap = 3 if kind in ("blocked", "claude") else 2
    flat = " ".join(text.split())
    if not flat:
        return []
    out = textwrap.wrap(flat, COLS - len(lead))
    if len(out) > cap:
        out = out[:cap]
        out[-1] = out[-1][:COLS - len(lead) - 1] + "…"
    return [(lead if i == 0 else " " * len(lead)) + line for i, line in enumerate(out)]


def draw(scenes, note):
    """An SVG that plays by CSS alone, so it runs inside GitHub's <img>. Reduced motion gets the first scene, still."""
    timed, clock = [], 0.0
    for title, events in scenes:
        start, y, lines = clock, 0, []
        clock += 0.7
        for kind, text in events:
            got = rows(kind, text)
            for line in got:
                lines.append((clock, y, kind, line))
                y += 1
            if got:
                clock += HOLD[kind]
        if y > ROWS:
            raise Failed(f"{title!r} needs {y} lines and the screen has {ROWS}")
        clock += 1.6
        timed.append((title, start, clock, lines))
    total, css, body = clock, [], []

    def show(name, a, b):
        """Visible from a to b seconds of each loop."""
        p, q = 100 * a / total, 100 * b / total
        before = f"0%,{p:.3f}%{{opacity:0}}" if a else ""
        after = f"{q:.3f}%,100%{{opacity:0}}" if b < total else ""
        css.append(f"@keyframes {name}{{{before}{p + 0.001 if a else 0:.3f}%,{q - 0.001 if b < total else 100:.3f}%"
                   f"{{opacity:1}}{after}}}.{name}{{animation:{name} {total:.2f}s infinite}}")

    n = 0
    for i, (title, start, end, lines) in enumerate(timed):
        show(f"s{i}", start, end)
        body.append(f'<g class="s s{i}"><text class="h" x="28" y="66">{html.escape(title)}</text>'
                    f'<text class="n" x="772" y="66" text-anchor="end">{i + 1} of {len(timed)}</text>')
        for at, y, kind, line in lines:
            show(f"l{n}", at, end)
            body.append(f'<text class="t l{n}" x="28" y="{104 + y * 23}" fill="{MARK[kind][1]}" '
                        f'xml:space="preserve">{html.escape(line)}</text>')
            n += 1
        body.append("</g>")
    still = "@media (prefers-reduced-motion:reduce){*{animation:none!important}.s{opacity:0}.s0{opacity:1}}"
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 384" role="img" aria-label="'
            f'Claude Code with the kit on: a delete is blocked, a push carrying a key is stopped, a deleted file is restored">'
            f'<style>text{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"DejaVu Sans Mono",monospace;white-space:pre}}'
            f'.h{{font-size:19px;font-weight:700;fill:#ffd479}}.n,.f{{font-size:13px;fill:#7d8590}}.t{{font-size:16px}}'
            f'{"".join(css)}{still}</style>'
            f'<rect width="800" height="384" rx="10" fill="#14181d"/><circle cx="26" cy="22" r="6" fill="#ff5f57"/>'
            f'<circle cx="46" cy="22" r="6" fill="#febc2e"/><circle cx="66" cy="22" r="6" fill="#28c840"/>'
            f'{"".join(body)}<text class="f" x="28" y="368">{html.escape(note)}</text></svg>\n'), total


def save(folder, data, note):
    svg, total = draw(data["scenes"], note)
    with open(os.path.join(folder, "clip.svg"), "w") as f:
        f.write(svg)
    print(f"{os.path.join(folder, 'clip.svg')}: {total:.1f} s")


def note(data):
    return f"Real Claude Code {data['claude']} sessions, {data['date']}. Waits cut, long lines shortened."


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--draw", action="store_true")
    ap.add_argument("--rehearse", action="store_true")
    a = ap.parse_args()
    path = os.path.join(DEMO, "clip.json")
    if a.draw:
        with open(path) as f:
            data = json.load(f)
        save(DEMO, data, note(data))
        return 0
    claude = None if a.rehearse else shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    t = tempfile.mkdtemp(prefix="pk-clip-")
    try:
        scenes = record(t, claude)
        if a.rehearse:
            save(tempfile.mkdtemp(prefix="pk-rehearsal-"), {"scenes": scenes}, "REHEARSAL: no Claude session ran")
            return 0
        version = subprocess.run([claude, "--version"], capture_output=True, text=True).stdout.split()
        need(version, "claude --version printed nothing")
        data = {"date": datetime.date.today().isoformat(), "claude": version[0], "scenes": scenes}
        draw(scenes, note(data))
        with open(path, "w") as f:
            f.write(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
        save(DEMO, data, note(data))
    except (Failed, subprocess.TimeoutExpired) as e:
        print(f"nothing saved: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(t, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
