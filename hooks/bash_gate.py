#!/usr/bin/env python3
"""The kit's one PreToolUse hook for Bash: runs the kit lock (Claude may not
turn the kit off) and then the installed pieces named on its command line, in
a single process. Guards run first and the first block
wins (exit 2, message on stderr), so a blocked command never costs a
snapshot; then ask-first, whose hold becomes Claude Code's permission prompt
(permissionDecision "ask"); undo runs last. A guard that crashes blocks and a
crashed ask-first holds, since neither can say the command is safe; a crashed
undo is skipped and named on stderr.
"""
import importlib
import json
import sys

from shellparse import bash_call

PIECES = {"guard-rm": ("guard_rm", "block"), "guard-push": ("guard_push", "block"),
          "ask-first": ("ask_first", "ask"), "undo": ("undo", "watch"), "undo-projects": ("undo", "watch")}
ORDER = {"block": 0, "ask": 1, "watch": 2}
ALWAYS = [("kit-lock", ("kit_lock", "block"))]


def main(names):
    call = bash_call()
    if not call:
        return 0
    import shellparse
    shellparse.ACTIVE = set(names)  # undo reads which of its two pieces are on
    notes, holds, done = [], [], set()
    for name, (module, func) in ALWAYS + [(n, PIECES[n]) for n in sorted(names, key=lambda n: ORDER[PIECES[n][1]])]:
        if (module, func) in done:
            continue
        done.add((module, func))
        try:
            message = getattr(importlib.import_module(module), func)(*call)
        except Exception as e:
            unchecked = (f"power-kit {name} could not check this command ({type(e).__name__}: {e}), so it ")
            if func == "block":
                print(unchecked + "stopped it. Ask the user to run it in their terminal; power-kit doctor checks the kit.",
                      file=sys.stderr)
                return 2
            if func == "ask":
                holds.append(unchecked + "waits for the user's yes.")
                continue
            print(f"power-kit {name}: skipped after an error ({e}). power-kit doctor checks it.", file=sys.stderr)
            continue
        if message and func == "watch":  # a watcher returns a note for Claude, never a block
            notes.append(message)
        elif message and func == "ask":
            holds.append(message)
        elif message:
            print(message, file=sys.stderr)
            return 2
    out = {"hookEventName": "PreToolUse"}
    if holds:
        out.update(permissionDecision="ask", permissionDecisionReason=" ".join(holds))
    if notes:
        out["additionalContext"] = " ".join(notes)
    if len(out) > 1:
        print(json.dumps({"hookSpecificOutput": out}))
    return 0


if __name__ == "__main__":
    sys.exit(main([n for n in sys.argv[1:] if n in PIECES]))
