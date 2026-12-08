import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from powerkit import installer as k  # noqa: E402

CLI = os.path.join(ROOT, "bin", "power-kit")
USER_SETTINGS = b'{\n    "model": "opus",\n  "hooks": {"PreToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "mine.sh"}]}]}\n}'


def snapshot(top):
    """Every path under top: bytes and mode for files, target for symlinks,
    mode for directories."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        out[dirpath] = ("dir", stat.S_IMODE(os.stat(dirpath).st_mode))
        for n in filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]:
            p = os.path.join(dirpath, n)
            if os.path.islink(p):
                out[p] = ("link", os.readlink(p))
            else:
                with open(p, "rb") as f:
                    out[p] = (f.read(), stat.S_IMODE(os.stat(p).st_mode))
    return out


def load(path):
    with open(path) as f:
        return json.load(f)


def cli(home, *args, stdin=""):
    """Run the CLI with HOME pointed inside the test's temp dir, so nothing it
    does (vault, undo store) can reach the real home."""
    top = os.path.dirname(home)
    env = dict(os.environ, HOME=top, POWER_KIT_UNDO_DIR=os.path.join(top, "undo"),
               POWER_KIT_MANAGED_SETTINGS=os.path.join(top, "no-managed-settings.json"))
    env.pop("CLAUDE_CONFIG_DIR", None)
    env.pop("XDG_DATA_HOME", None)
    return subprocess.run([sys.executable, CLI, "--claude-home", home, *args],
                          input=stdin, capture_output=True, text=True, env=env)


class RoundTrip(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.top = self.tmp.name
        self.home = os.path.join(self.top, ".claude")

    def tearDown(self):
        self.tmp.cleanup()

    def populate(self):
        os.makedirs(os.path.join(self.home, "skills", "own"))
        with open(os.path.join(self.home, "settings.json"), "wb") as f:
            f.write(USER_SETTINGS)
        os.chmod(os.path.join(self.home, "settings.json"), 0o600)
        with open(os.path.join(self.home, "skills", "own", "SKILL.md"), "w") as f:
            f.write("mine\n")

    def test_byte_exact_on_empty_machine(self):
        before = snapshot(self.top)
        k.install(self.home, ["guard-rm"])
        self.assertNotEqual(snapshot(self.top), before)
        self.assertEqual(k.uninstall(self.home), [])
        self.assertEqual(snapshot(self.top), before)

    def test_byte_exact_with_existing_settings(self):
        self.populate()
        before = snapshot(self.top)
        k.install(self.home, ["guard-rm"])
        settings = load(os.path.join(self.home, "settings.json"))
        self.assertEqual(settings["model"], "opus")
        self.assertEqual(len(settings["hooks"]["PreToolUse"]), 2)  # the user's Edit hook plus the gate
        self.assertEqual(k.uninstall(self.home), [])
        self.assertEqual(snapshot(self.top), before)

    def test_crash_at_any_write_still_uninstalls_byte_exact(self):
        self.populate()
        before = snapshot(self.top)
        total = sum(kind == "file" for kind, _, _ in k.plan(self.home, sorted(k.COMPONENTS),
                                                             os.path.join(self.top, "v")))
        dirs = sum(kind == "dir" for kind, _, _ in k.plan(self.home, sorted(k.COMPONENTS),
                                                            os.path.join(self.top, "v")))
        real_write, real_dir = k.atomic_write, k.make_dir
        cases = ([("before write", n) for n in range(1, total + 1)] +
                 [("after write", n) for n in range(1, total + 1)] +
                 [("making a folder", n) for n in range(1, dirs + 1)])
        for when, stop in cases:
            with self.subTest(when=when, stop=stop):
                calls = []

                def failing_write(path, data, mode):
                    if path.endswith("ledger.json"):
                        return real_write(path, data, mode)
                    calls.append(path)
                    if when == "before write" and len(calls) == stop:
                        raise OSError("disk full")
                    real_write(path, data, mode)
                    if when == "after write" and len(calls) == stop:
                        raise OSError("killed")

                def failing_dir(path):
                    calls.append(path)
                    if len(calls) == stop:
                        raise OSError("no space")
                    real_dir(path)
                if when == "making a folder":
                    k.make_dir = failing_dir
                else:
                    k.atomic_write = failing_write
                try:
                    with self.assertRaises(OSError):
                        k.install(self.home, sorted(k.COMPONENTS), os.path.join(self.top, "v"))
                finally:
                    k.atomic_write, k.make_dir = real_write, real_dir
                if os.path.exists(os.path.join(self.home, k.STATE)):
                    k.uninstall(self.home)
                self.assertEqual(snapshot(self.top), before)

    def test_symlinked_settings_stay_a_link(self):
        dots = os.path.join(self.top, "dotfiles")
        os.makedirs(dots)
        target = os.path.join(dots, "claude-settings.json")
        with open(target, "wb") as f:
            f.write(USER_SETTINGS)
        os.makedirs(self.home)
        link = os.path.join(self.home, "settings.json")
        os.symlink(target, link)
        before = snapshot(self.top)
        k.install(self.home, ["guard-rm"])
        self.assertTrue(os.path.islink(link))
        self.assertIn("PreToolUse", load(target)["hooks"])
        self.assertEqual(k.uninstall(self.home), [])
        self.assertEqual(snapshot(self.top), before)
        self.assertEqual(os.readlink(link), target)

    def test_claude_file_tools_denied_on_the_kit(self):
        self.populate()
        k.install(self.home, ["guard-rm"])
        kit = os.path.join(self.home, k.STATE)
        deny = load(os.path.join(self.home, "settings.json"))["permissions"]["deny"]
        self.assertIn(f"Edit(/{kit}/**)", deny)
        self.assertIn(f"Write(/{kit}/**)", deny)
        path = os.path.join(self.home, "settings.json")
        s = load(path)
        s["theme"] = "dark"
        with open(path, "w") as f:
            f.write(json.dumps(s))
        k.uninstall(self.home)
        self.assertNotIn("permissions", load(path))

    def test_uninstall_keeps_vault_notes_and_snapshots(self):
        """The uninstall confirm promises both stay."""
        vault = os.path.join(self.top, "v")
        self.assertEqual(cli(self.home, "--yes", "install", "--vault", vault).returncode, 0)
        note = os.path.join(vault, "mine.md")
        snap = os.path.join(self.top, "undo", "20261203-000000", "manifest.json")
        os.makedirs(os.path.dirname(snap))
        for path in (note, snap):
            with open(path, "w") as f:
                f.write("keep")
        run = cli(self.home, "--yes", "uninstall")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Your vault notes and undo snapshots stay.", run.stdout)
        self.assertTrue(os.path.exists(note) and os.path.exists(snap))

    def test_ledger_is_private(self):
        k.install(self.home, ["guard-rm"])
        mode = stat.S_IMODE(os.stat(os.path.join(self.home, k.STATE, "ledger.json")).st_mode)
        self.assertEqual(mode, 0o600)

    def test_disable_keeps_an_edited_skill_and_the_other_pieces(self):
        vault = os.path.join(self.top, "v")
        k.install(self.home, sorted(k.COMPONENTS), vault)
        skill = os.path.join(self.home, "skills", "memory-recall", "SKILL.md")
        with open(skill, "a") as f:
            f.write("my note\n")
        ledger = k.load_ledger(self.home)
        k.reinstall(self.home, sorted(set(k.COMPONENTS) - {"undo"}), ledger["vault"], ledger["protect"])
        self.assertEqual(k.load_ledger(self.home)["components"], sorted(set(k.COMPONENTS) - {"undo"}))
        with open(skill) as f:
            self.assertTrue(f.read().endswith("my note\n"))

    def test_reinstall_conflict_changes_nothing(self):
        k.install(self.home, ["guard-rm"])
        skill = os.path.join(self.home, "skills", "memory-recall", "SKILL.md")
        os.makedirs(os.path.dirname(skill))
        with open(skill, "w") as f:
            f.write("the user's own\n")
        before = snapshot(self.top)
        with self.assertRaises(k.KitError):
            k.reinstall(self.home, ["guard-rm", "memory"], os.path.join(self.top, "v"), [])
        self.assertEqual(snapshot(self.top), before)

    def test_enable_again_refreshes_the_guards(self):
        self.populate()
        vault, keep = os.path.join(self.top, "v"), os.path.join(self.top, "keep")
        ledger = k.install(self.home, ["guard-rm", "memory"], vault, [keep])
        want = snapshot(self.home)
        hook = os.path.join(self.home, k.STATE, "hooks", "shellparse.py")
        old = b"# an older version\n"
        with open(hook, "wb") as f:
            f.write(old)
        next(e for e in ledger["entries"] if e["path"] == hook)["written"] = k.sha(old)
        k.save_ledger(self.home, ledger)
        out = cli(self.home, "enable", "guard-rm")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(snapshot(self.home), want)

    def test_user_edit_after_install_is_kept(self):
        self.populate()
        k.install(self.home, ["guard-rm"])
        path = os.path.join(self.home, "settings.json")
        s = load(path)
        s["theme"] = "dark"
        with open(path, "w") as f:
            f.write(json.dumps(s))
        report = k.uninstall(self.home)
        self.assertTrue(any("not byte-exact" in r for r in report))
        after = load(path)
        self.assertEqual(after["theme"], "dark")
        self.assertEqual(after["hooks"], json.loads(USER_SETTINGS)["hooks"])
        self.assertFalse(os.path.exists(os.path.join(self.home, k.STATE)))

    def test_invalid_settings_refused_untouched(self):
        os.makedirs(self.home)
        with open(os.path.join(self.home, "settings.json"), "w") as f:
            f.write("{not json")
        before = snapshot(self.top)
        with self.assertRaises(k.KitError):
            k.install(self.home, ["guard-rm"])
        self.assertEqual(snapshot(self.top), before)

    def test_second_install_refused(self):
        k.install(self.home, ["guard-rm"])
        with self.assertRaises(k.KitError):
            k.install(self.home, ["guard-rm"])

    def test_byte_exact_after_hooks_have_run(self):
        before = snapshot(self.top)
        k.install(self.home, ["guard-rm", "undo"])
        for entry in load(os.path.join(self.home, "settings.json"))["hooks"]["PreToolUse"]:
            cmd = entry["hooks"][0]["command"]
            subprocess.run(shlex.split(cmd), capture_output=True, text=True,
                           env=dict(os.environ, POWER_KIT_UNDO_DIR=os.path.join(self.top, "u")),
                           input=json.dumps({"tool_name": "Bash", "cwd": self.top,
                                             "tool_input": {"command": "ls"}}))
        self.assertEqual(k.uninstall(self.home), [])
        self.assertEqual(snapshot(self.top), before)

    def test_installed_gate_carries_the_kit_lock(self):
        k.install(self.home, ["undo"])
        cmd = load(os.path.join(self.home, "settings.json"))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        payload = json.dumps({"tool_name": "Bash", "cwd": "/tmp",
                              "tool_input": {"command": "power-kit disable undo"}})
        p = subprocess.run(shlex.split(cmd), input=payload, capture_output=True, text=True)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("only the user", p.stderr)

    def test_installed_hook_bites(self):
        k.install(self.home, ["guard-rm"])
        settings = load(os.path.join(self.home, "settings.json"))
        cmd = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        payload = json.dumps({"tool_name": "Bash", "cwd": "/tmp",
                              "tool_input": {"command": "rm -rf ~"}})
        p = subprocess.run(shlex.split(cmd), input=payload, capture_output=True, text=True)
        self.assertEqual(p.returncode, 2, p.stderr)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, ".claude")

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_changes_nothing(self):
        p = cli(self.home, "plan")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("create file", p.stdout)
        self.assertFalse(os.path.exists(self.home))

    def test_install_needs_yes_off_terminal(self):
        p = cli(self.home, "install")
        self.assertEqual(p.returncode, 1)
        self.assertFalse(os.path.exists(self.home))

    def test_turning_off_needs_a_human(self):
        self.assertEqual(cli(self.home, "--yes", "install").returncode, 0)
        before = snapshot(self.home)
        self.assertEqual(cli(self.home, "uninstall").returncode, 1)
        self.assertEqual(cli(self.home, "disable", "guard-rm").returncode, 1)
        self.assertEqual(snapshot(self.home), before)

    def test_disable_then_status(self):
        self.assertEqual(cli(self.home, "--yes", "install").returncode, 0)
        self.assertIn("guard-rm", cli(self.home, "status").stdout)
        p = cli(self.home, "--yes", "disable", "guard-rm")
        self.assertEqual(p.returncode, 0, p.stderr)
        status = cli(self.home, "status").stdout
        self.assertIn("undo", status)
        self.assertNotIn("guard-rm", status)
        for piece in sorted(set(k.COMPONENTS) - {"guard-rm"}):
            self.assertEqual(cli(self.home, "--yes", "disable", piece).returncode, 0)
        self.assertIn("power-kit is not installed.", cli(self.home, "status").stdout)
        self.assertFalse(os.path.exists(self.home))

    def test_protect_flag_and_vault_default(self):
        vault = os.path.join(self.tmp.name, "v")
        self.assertEqual(cli(self.home, "--yes", "install", "--vault", vault).returncode, 0)
        self.assertEqual(k.load_ledger(self.home)["protect"], [vault])
        cli(self.home, "--yes", "uninstall")
        self.assertEqual(cli(self.home, "--yes", "install", "guard-rm", "--protect", "/data/a", "/data/b").returncode, 0)
        self.assertEqual(k.load_ledger(self.home)["protect"], ["/data/a", "/data/b"])

    def test_all_pieces_round_trip(self):
        os.makedirs(self.home)
        before = snapshot(self.tmp.name)
        self.assertEqual(cli(self.home, "--yes", "install").returncode, 0)
        hooks = load(os.path.join(self.home, "settings.json"))["hooks"]
        expected = [h for c in k.COMPONENTS.values() for h in c.get("hooks", [])]
        self.assertEqual(len(hooks["PreToolUse"]), 1)
        gate = hooks["PreToolUse"][0]["hooks"][0]["command"]
        self.assertEqual(shlex.split(gate)[3:], sorted(n for n, c in k.COMPONENTS.items() if c.get("bash")))
        self.assertEqual(set(hooks), {"PreToolUse"} | {e for e, _, _ in expected})
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "claude-memory", "MEMORY.md")))
        self.assertIn("is back byte for byte", cli(self.home, "--yes", "uninstall").stdout)
        self.assertEqual(snapshot(self.tmp.name), before)


if __name__ == "__main__":
    unittest.main()
