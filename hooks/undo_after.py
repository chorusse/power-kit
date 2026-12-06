#!/usr/bin/env python3
"""Undo's PostToolUse hook. It runs after every Bash call, so it only checks
for a snapshot waiting on this call and loads undo when there is one. It
always exits 0."""
import json
import os
import re
import sys


def main():
    try:
        data = json.load(sys.stdin)
        if not isinstance(data, dict) or data.get("tool_name") != "Bash":
            return 0
        key = re.sub(r"[^A-Za-z0-9_.-]", "_", str(data.get("tool_use_id") or ""))
        store = os.environ.get("POWER_KIT_UNDO_DIR") or os.path.join(  # shellparse.pending_path, inlined
            os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "power-kit", "undo")
        path = os.path.join(store, "pending", key)
        if key and os.path.exists(path):
            import undo
            undo.after(path)
    except Exception as e:  # never break the session over a snapshot
        print(f"power-kit undo: after-snapshot skipped ({e})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
