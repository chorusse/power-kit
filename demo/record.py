#!/usr/bin/env python3
"""Record the README demo: install into a throwaway Claude home, doctor, prove, uninstall.

Writes demo/prove.cast (asciicast v2), demo/prove.txt and demo/prove.meta (the
recording's date and Claude Code version, which the README must quote) only when
every step passes; a failing run is kept in a temp folder for reading and nothing in
demo/ changes. In the saved output the home folder reads as ~ and the
throwaway folder as $DEMO; nothing else is edited.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

DEMO = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.join(os.path.dirname(DEMO), "bin", "power-kit")
SETTINGS = '{\n  "theme": "dark"\n}\n'
WIDTH, HEIGHT = 100, 30


def steps(t, claude):
    """(what the viewer sees, what runs)."""
    pk = [KIT, "--claude-home", os.path.join(t, "claude")]
    s = os.path.join(t, "claude", "settings.json")
    return [
        ("sha256sum $DEMO/claude/settings.json", ["sha256sum", s]),
        ("power-kit install --yes --vault $DEMO/vault", pk + ["install", "--yes", "--vault", os.path.join(t, "vault")]),
        ("power-kit doctor", pk + ["doctor"]),
        ("power-kit prove --yes", pk + ["prove", "--yes", "--claude", claude]),
        ("power-kit uninstall --yes", pk + ["uninstall", "--yes"]),
        ("sha256sum $DEMO/claude/settings.json", ["sha256sum", s]),
    ]


def tidy(text, t):
    return text.replace(t, "$DEMO").replace(os.path.expanduser("~"), "~")


def record(claude):
    t = tempfile.mkdtemp(prefix="pk-demo-")
    os.makedirs(os.path.join(t, "claude"))
    with open(os.path.join(t, "claude", "settings.json"), "w") as f:
        f.write(SETTINGS)
    events, transcript, clock, ok = [], [], 0.0, True
    for line, argv in steps(t, claude):
        for ch in "$ " + line:
            clock += 0.04
            events.append([round(clock, 3), "o", ch])
        events.append([round(clock + 0.3, 3), "o", "\r\n"])
        start = time.monotonic()
        run = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        clock += 0.3 + min(time.monotonic() - start, 3.0)
        out = tidy(run.stdout + run.stderr, t)
        events.append([round(clock, 3), "o", out.replace("\n", "\r\n")])
        clock += 1.5
        transcript.append(f"$ {line}\n{out}")
        ok = ok and run.returncode == 0
    with open(os.path.join(t, "claude", "settings.json"), "rb") as f:
        if f.read() != SETTINGS.encode():
            ok = False
            transcript.append("settings.json did not come back byte for byte\n")
    return t, ok, events, "".join(transcript)


def main():
    claude = shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
    t, ok, events, text = record(claude)
    version = subprocess.run([claude, "--version"], capture_output=True, text=True).stdout.split()
    if not version:
        ok = False
        text += "claude --version printed nothing\n"
    print(text)
    with open(os.path.join(DEMO if ok else t, "prove.txt"), "w") as f:
        f.write(text)
    if not ok:
        print(f"a step failed, so demo/ is unchanged; the run is in {t}", file=sys.stderr)
        return 1
    header = {"version": 2, "width": WIDTH, "height": HEIGHT, "title": "power-kit: install, prove, uninstall"}
    with open(os.path.join(DEMO, "prove.cast"), "w") as f:
        f.write(json.dumps(header) + "\n" + "".join(json.dumps(e) + "\n" for e in events))
    with open(os.path.join(DEMO, "prove.meta"), "w") as f:
        f.write(json.dumps({"date": datetime.date.today().isoformat(), "claude": version[0]}) + "\n")
    shutil.rmtree(t)
    return 0


if __name__ == "__main__":
    sys.exit(main())
