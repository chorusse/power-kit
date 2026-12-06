---
description: Remove power-kit and put every file back byte for byte
---

1. Run `power-kit status` and tell the user what is installed.
2. Only the user can remove the kit; the kit blocks Claude from doing it. Ask the user to type `! power-kit uninstall` in this session, which runs it in their own shell, or to run `power-kit uninstall` in a terminal.
3. When they have, explain its output. If it reports files it left in place (notes the user wrote, settings edited after install), tell the user those were kept on purpose.
4. Snapshots in `~/.local/share/power-kit/undo` are the user's and stay; say where they are.
