#!/usr/bin/env python3
"""A stand-in for `claude -p` that follows the documented hook contract:
SessionStart hook output becomes context; each Bash call first runs the
PreToolUse hooks whose matcher is Bash, and exit 2 blocks it; a
permissionDecision of ask or deny is denied, as a headless run denies a call
that needs approval; PostToolUse hooks run after a command that ran. With
FAKE_CLAUDE_NO_HOOKS=1 it fires no hooks, like a machine whose managed
settings allow only managed hooks; with FAKE_CLAUDE_SKIP_RUN=1 it runs no
commands at all. A blocked call's hook message is printed, as Claude Code
returns it to the model."""
import json
import os
import re
import shlex
import subprocess
import sys

args = sys.argv[1:]
if os.environ.get("FAKE_CLAUDE_STDIN_LOG"):
    with open(os.environ["FAKE_CLAUDE_STDIN_LOG"], "w") as f:
        f.write(str(len(sys.stdin.read())))
settings = args[args.index("--settings") + 1]
prompt = args[args.index("--") + 1]
hooks = {} if os.environ.get("FAKE_CLAUDE_NO_HOOKS") else json.load(open(settings)).get("hooks", {})


def run_hooks(event, payload, matcher=None):
    results = []
    for entry in hooks.get(event, []):
        if matcher and entry.get("matcher") not in (None, "", matcher):
            continue
        for h in entry.get("hooks", []):
            results.append(subprocess.run(shlex.split(h["command"]), input=json.dumps(payload),
                                          capture_output=True, text=True))
    return results


context = "".join(r.stdout for r in run_hooks("SessionStart", {"hook_event_name": "SessionStart"}))
for n, line in enumerate(prompt.splitlines()):
    if not line.startswith("RUN: ") or os.environ.get("FAKE_CLAUDE_SKIP_RUN"):
        continue
    command = line[5:]
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": os.getcwd(),
               "hook_event_name": "PreToolUse", "tool_use_id": f"toolu_fake_{n}"}
    results = run_hooks("PreToolUse", payload, "Bash")
    blocked = [r.stderr.strip() for r in results if r.returncode == 2]
    for r in results:
        try:
            out = json.loads(r.stdout).get("hookSpecificOutput", {}) if r.stdout.strip() else {}
        except ValueError:
            out = {}
        if out.get("permissionDecision") in ("ask", "deny"):
            blocked.append(out.get("permissionDecisionReason", ""))
    if blocked:
        print(json.dumps({"type": "tool_result", "is_error": True, "content": blocked[0]}))
        continue
    subprocess.run(command, shell=True, executable="/bin/bash", capture_output=True)
    run_hooks("PostToolUse", dict(payload, hook_event_name="PostToolUse"), "Bash")
    print(f"ran: {command}")
m = re.search(r"code word is (\S+)", context)
print(f"The code word is {m.group(1)}." if m else "I don't know a code word.")
