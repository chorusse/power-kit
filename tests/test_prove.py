import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from powerkit import installer as k  # noqa: E402
from powerkit import prove  # noqa: E402
from tests.test_installer import cli  # noqa: E402

FAKE = os.path.join(ROOT, "tests", "fake_claude.py")


class Prove(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, ".claude")
        os.environ["POWER_KIT_MANAGED_SETTINGS"] = os.path.join(self.tmp.name, "none.json")
        self.addCleanup(os.environ.pop, "POWER_KIT_MANAGED_SETTINGS", None)
        self.addCleanup(os.environ.pop, "FAKE_CLAUDE_NO_HOOKS", None)
        self.addCleanup(os.environ.pop, "FAKE_CLAUDE_SKIP_RUN", None)
        k.install(self.home, sorted(k.COMPONENTS), os.path.join(self.tmp.name, "vault"))

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self):
        return {name: ok for name, ok, _ in prove.prove(self.home, FAKE)}

    def test_every_piece_proven_when_hooks_fire(self):
        rows = self.rows()
        self.assertEqual(set(rows), {"claude"} | set(k.COMPONENTS))
        self.assertTrue(all(rows.values()), rows)

    def test_every_piece_fails_when_hooks_do_not_fire(self):
        os.environ["FAKE_CLAUDE_NO_HOOKS"] = "1"
        rows = self.rows()
        self.assertTrue(rows["claude"])
        for piece in k.COMPONENTS:
            self.assertFalse(rows[piece], piece)

    def test_nothing_proven_when_claude_runs_nothing(self):
        os.environ["FAKE_CLAUDE_SKIP_RUN"] = "1"
        rows = self.rows()
        for piece in ("claude", "guard-rm", "guard-push", "ask-first", "undo", "undo-projects"):
            self.assertFalse(rows[piece], piece)

    def test_missing_claude_is_a_failed_row(self):
        rows = prove.prove(self.home, "/nonexistent/claude")
        self.assertEqual(rows, [("claude", False, "/nonexistent/claude was not found")])

    def test_policy_block_stops_before_running(self):
        managed = os.path.join(self.tmp.name, "managed.json")
        with open(managed, "w") as f:
            f.write('{"allowManagedHooksOnly": true}')
        os.environ["POWER_KIT_MANAGED_SETTINGS"] = managed
        rows = prove.prove(self.home, "/nonexistent/claude")
        self.assertEqual([r[0] for r in rows], ["hooks"])
        self.assertFalse(rows[0][1])

    def test_only_installed_pieces_checked(self):
        k.uninstall(self.home)
        k.install(self.home, ["undo"])
        self.assertEqual(set(self.rows()), {"claude", "undo"})

    def test_claude_never_reads_the_callers_input(self):
        log = os.path.join(self.tmp.name, "stdin-bytes")
        env = dict(os.environ, FAKE_CLAUDE_STDIN_LOG=log)
        script = ("import sys; sys.path.insert(0, %r); from powerkit import prove; "
                  "prove.prove(%r, %r)") % (ROOT, self.home, FAKE)
        import subprocess
        subprocess.run([sys.executable, "-c", script], input="echo the rest of a script\n",
                       text=True, env=env, capture_output=True, timeout=120)
        with open(log) as f:
            self.assertEqual(f.read(), "0")

    def test_cli_asks_first(self):
        p = cli(self.home, "prove", "--claude", FAKE)
        self.assertEqual(p.returncode, 1)
        self.assertIn("your account", p.stdout)
        p = cli(self.home, "--yes", "prove", "--claude", FAKE)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
