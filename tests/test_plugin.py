import json
import os
import re
import shutil
import struct
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "bin", "power-kit")


class Plugin(unittest.TestCase):
    def test_manifests_parse_and_point_at_this_plugin(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json")) as f:
            plugin = json.load(f)
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json")) as f:
            market = json.load(f)
        self.assertEqual(market["plugins"][0]["name"], plugin["name"])
        self.assertEqual(market["plugins"][0]["source"], "./")

    def test_icon_meets_the_directory_rules(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json")) as f:
            icon = os.path.join(ROOT, json.load(f)["icon"])
        with open(icon, "rb") as f:
            head = f.read(24)
        self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", head[16:24])
        self.assertEqual(width, height)
        self.assertTrue(512 <= width <= 2048)
        self.assertLess(os.path.getsize(icon), 2 * 1024 * 1024)

    def test_plugin_registers_no_hooks(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "hooks", "hooks.json")))
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json")) as f:
            self.assertNotIn("hooks", json.load(f))

    def test_every_command_line_is_a_real_subcommand(self):
        help_text = subprocess.run(["python3", CLI, "--help"], capture_output=True, text=True).stdout
        subs = set(re.search(r"\{([a-z,]+)\}", help_text).group(1).split(","))
        found = set()
        for name in os.listdir(os.path.join(ROOT, "commands")):
            with open(os.path.join(ROOT, "commands", name)) as f:
                found |= set(re.findall(r"`power-kit ([a-z]+)", f.read()))
        self.assertTrue(found)
        self.assertLessEqual(found, subs)

    @unittest.skipUnless(shutil.which("claude"), "claude CLI not installed")
    def test_claude_validates_it(self):
        p = subprocess.run(["claude", "plugin", "validate", ROOT, "--json"], capture_output=True, text=True)
        report = json.loads(p.stdout)
        self.assertTrue(report["success"])
        self.assertEqual(report["provides"]["hooks"], [])


if __name__ == "__main__":
    unittest.main()
