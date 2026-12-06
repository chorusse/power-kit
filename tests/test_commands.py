import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tests.test_installer import cli  # noqa: E402


def command_lines():
    """Every `power-kit ...` line the plugin's commands give Claude, with the
    setup command's install variant spelled out."""
    lines = []
    for name in sorted(os.listdir(os.path.join(ROOT, "commands"))):
        with open(os.path.join(ROOT, "commands", name)) as f:
            text = f.read()
        lines += re.findall(r"`(power-kit [^`]+)`", text)
        if "`install --yes` in place of `plan`" in text:
            lines += [l.replace("power-kit plan", "power-kit install --yes", 1)
                      for l in re.findall(r"`(power-kit plan [^`]+)`", text)]
    return lines


class Commands(unittest.TestCase):
    def test_every_line_claude_is_told_to_run_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, ".claude")
            fill = {"<pieces>": "guard-rm undo memory", "<folder>": os.path.join(tmp, "vault"),
                    "<folders>": os.path.join(tmp, "vault")}
            order = {"plan": 0, "install": 1, "doctor": 2, "status": 3}
            lines = [l for l in command_lines() if l.split()[1] in order]
            self.assertEqual({l.split()[1] for l in lines}, set(order))
            for line in sorted(lines, key=lambda l: order[l.split()[1]]):
                for key, value in fill.items():
                    line = line.replace(key, value)
                with self.subTest(line=line):
                    p = cli(home, *line.split()[1:])
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
