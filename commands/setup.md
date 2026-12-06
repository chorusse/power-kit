---
description: Install power-kit (rm guard, push guard, undo, memory) from a plan you approve first
---

Install power-kit for the user. The installer is the `power-kit` command this plugin puts on PATH; it owns every change and can remove them byte for byte.

1. Ask the user, in one message, with the defaults shown:
   - which pieces: guard-rm, guard-push, undo, memory (default: all)
   - the memory vault folder (default `~/claude-memory`)
   - extra folders the rm guard must protect (default: the vault)
2. Run `power-kit plan <pieces> --vault <folder> --protect <folders>` and show the user the full output. Change nothing yet.
3. Only after the user says yes, run the same command with `install --yes` in place of `plan`.
4. Run `power-kit doctor` and show every line. If a line says FAIL, explain it in plain words.
5. Tell the user to restart Claude Code so the hooks load, and that `/power-kit:uninstall` removes everything.
