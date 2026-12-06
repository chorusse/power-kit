import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from powerkit import installer as k  # noqa: E402
from powerkit import setup as intake  # noqa: E402
from tests.test_installer import cli, snapshot  # noqa: E402


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.setdefault("POWER_KIT_MANAGED_SETTINGS", os.path.join(self.tmp.name, "none.json"))
        self.addCleanup(os.environ.pop, "POWER_KIT_MANAGED_SETTINGS", None)
        self.top = self.tmp.name
        self.home = os.path.join(self.top, ".claude")
        self.vault = os.path.join(self.top, "notes")

    def tearDown(self):
        self.tmp.cleanup()

    def run_setup(self, answers):
        said = []
        it = iter(answers)
        code = intake.setup(self.home, lambda prompt: next(it), said.append)
        return code, "\n".join(said)

    def test_full_intake_installs_and_doctor_passes(self):
        start = time.monotonic()
        code, out = self.run_setup(["", "", self.vault, "", "y"])
        self.assertLess(time.monotonic() - start, 30)
        self.assertEqual(code, 0, out)
        for piece in intake.PIECES:
            self.assertIn(f"ok     {piece}", out)
        self.assertEqual(k.load_ledger(self.home)["protect"], [self.vault])

    def test_no_means_nothing_written(self):
        before = snapshot(self.top)
        code, out = self.run_setup(["", "", self.vault, "", "n"])
        self.assertEqual(code, 1)
        self.assertIn("Nothing changed", out)
        self.assertEqual(snapshot(self.top), before)

    def test_existing_vault_is_counted(self):
        os.makedirs(self.vault)
        for i in range(3):
            with open(os.path.join(self.vault, f"n{i}.md"), "w") as f:
                f.write("x")
        _, out = self.run_setup(["", "memory", self.vault, "y"])
        self.assertIn("Found 3 notes", out)

    def test_pick_one_piece(self):
        code, out = self.run_setup(["", "undo", "y"])
        self.assertEqual(code, 0, out)
        self.assertEqual(k.load_ledger(self.home)["components"], ["undo"])

    def test_doctor_catches_each_broken_hook(self):
        self.run_setup(["", "", self.vault, "", "y"])
        self.assertTrue(all(ok for _, ok, _ in intake.doctor(self.home)))
        for piece, script in [("guard-rm", "guard_rm.py"), ("guard-push", "guard_push.py"), ("ask-first", "ask_first.py"),
                              ("undo", "undo.py"), ("undo", "treesnap.py"), ("undo-projects", "undo_after.py"), ("memory", "memory.py")]:
            path = os.path.join(self.home, k.STATE, "hooks", script)
            with open(path) as f:
                good = f.read()
            with open(path, "w") as f:
                f.write("import sys\nsys.exit(0)\n")
            with self.subTest(piece=piece):
                results = dict((n, ok) for n, ok, _ in intake.doctor(self.home))
                self.assertFalse(results[piece])
            with open(path, "w") as f:
                f.write(good)

    def test_doctor_catches_a_broken_file_copy(self):
        self.run_setup(["", "", self.vault, "", "y"])
        path = os.path.join(self.home, k.STATE, "hooks", "undo.py")
        with open(path) as f:
            good = f.read()
        self.assertIn('        elif name == "rm":', good)
        with open(path, "w") as f:
            f.write(good.replace('        elif name == "rm":', "        elif False:"))
        results = dict((n, ok) for n, ok, _ in intake.doctor(self.home))
        self.assertFalse(results["undo"], "whole-project snapshots still work; per-file copies do not")
        self.assertTrue(results["undo-projects"])

    def test_after_hook_also_runs_when_a_command_fails(self):
        self.run_setup(["", "undo-projects", "y"])
        with open(os.path.join(self.home, "settings.json")) as f:
            hooks = json.load(f)["hooks"]
        for event in ("PostToolUse", "PostToolUseFailure"):
            commands = [h["command"] for e in hooks.get(event, []) if e.get("matcher") == "Bash" for h in e["hooks"]]
            self.assertTrue(any("undo_after.py" in c for c in commands), event)

    def test_doctor_catches_a_missing_after_hook(self):
        self.run_setup(["", "", self.vault, "", "y"])
        path = os.path.join(self.home, "settings.json")
        with open(path) as f:
            settings = json.load(f)
        del settings["hooks"]["PostToolUse"]
        with open(path, "w") as f:
            json.dump(settings, f)
        results = dict((n, ok) for n, ok, _ in intake.doctor(self.home))
        self.assertFalse(results["undo-projects"])
        self.assertTrue(results["undo"])

    def test_protected_folder_survives_enable_disable(self):
        self.run_setup(["", "", self.vault, "", "y"])
        p = cli(self.home, "--yes", "disable", "undo")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(k.load_ledger(self.home)["protect"], [self.vault])
        self.assertEqual(k.load_ledger(self.home)["vault"], self.vault)

    def test_hook_policy_blocks_are_reported(self):
        managed = os.path.join(self.top, "managed-settings.json")
        with open(managed, "w") as f:
            f.write('{"allowManagedHooksOnly": true}')
        os.environ["POWER_KIT_MANAGED_SETTINGS"] = managed
        try:
            code, out = self.run_setup(["", "", self.vault, "", "y"])
            self.assertEqual(code, 1)
            self.assertIn("allowManagedHooksOnly", out)
            self.assertIn("FAILED hooks", out)
            with open(managed, "w") as f:
                f.write('{}')
            with open(os.path.join(self.home, "settings.json")) as f:
                settings = f.read()
            with open(os.path.join(self.home, "settings.json"), "w") as f:
                f.write(settings.replace('{\n', '{\n  "disableAllHooks": true,\n', 1))
            names = {n: ok for n, ok, _ in intake.doctor(self.home)}
            self.assertFalse(names["hooks"])
        finally:
            os.environ.pop("POWER_KIT_MANAGED_SETTINGS")

    def test_managed_only_flag_ignored_in_user_settings(self):
        os.makedirs(self.home)
        with open(os.path.join(self.home, "settings.json"), "w") as f:
            f.write('{"allowManagedHooksOnly": true}')
        self.assertEqual(intake.hook_blockers(self.home), [])

    def test_clean_policy_passes(self):
        os.environ["POWER_KIT_MANAGED_SETTINGS"] = os.path.join(self.top, "absent.json")
        try:
            self.run_setup(["", "", self.vault, "", "y"])
            self.assertTrue(dict((n, ok) for n, ok, _ in intake.doctor(self.home))["hooks"])
        finally:
            os.environ.pop("POWER_KIT_MANAGED_SETTINGS")

    def test_gate_command_found_only_for_installed_pieces(self):
        self.run_setup(["", "undo", "y"])
        self.assertIsNotNone(intake.installed_command(self.home, "undo", "PreToolUse"))
        self.assertIsNone(intake.installed_command(self.home, "guard-rm", "PreToolUse"))

    def test_installed_command_matches_event(self):
        self.run_setup(["", "memory", self.vault, "y"])
        self.assertIsNotNone(intake.installed_command(self.home, "memory", "SessionStart"))
        self.assertIsNone(intake.installed_command(self.home, "memory", "PreToolUse"))

    def test_doctor_works_where_commits_sign(self):
        cfg = os.path.join(self.top, "gitconfig")
        with open(cfg, "w") as f:
            f.write("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = /nonexistent/gpg\n")
        os.environ["GIT_CONFIG_GLOBAL"] = cfg
        self.addCleanup(os.environ.pop, "GIT_CONFIG_GLOBAL", None)
        self.run_setup(["", "guard-push", "y"])
        self.assertTrue(dict((n, ok) for n, ok, _ in intake.doctor(self.home))["guard-push"])

    def test_cli_doctor(self):
        self.run_setup(["", "", self.vault, "", "y"])
        p = cli(self.home, "doctor")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.count("ok  "), len(intake.PIECES) + 1)


if __name__ == "__main__":
    unittest.main()
