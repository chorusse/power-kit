import json
import os
import shutil
import tempfile
import unittest

from tests.hooks_home import run_gate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.hooks = os.path.join(self.tmp.name, "claude", "power-kit", "hooks")
        shutil.copytree(os.path.join(ROOT, "hooks"), self.hooks)
        self.bash_gate = os.path.join(self.hooks, "bash_gate.py")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)
        self.store = os.path.join(self.tmp.name, "store")

    def tearDown(self):
        self.tmp.cleanup()

    def gate(self, command, *pieces, home=None):
        env = dict(os.environ, POWER_KIT_UNDO_DIR=self.store, HOME=home or os.environ["HOME"],
                   POWER_KIT_PROTECT=os.path.join(self.work, "keep"))
        return run_gate(command, *pieces, cwd=self.work, env=env, gate=self.bash_gate)

    def snapshots(self):
        return os.listdir(self.store) if os.path.isdir(self.store) else []

    def test_block_means_no_snapshot(self):
        os.makedirs(os.path.join(self.work, "keep"))
        p = self.gate("rm -rf keep", "undo", "guard-rm")
        self.assertEqual(p.returncode, 2)
        self.assertIn("is protected", p.stderr)
        self.assertEqual(self.snapshots(), [])

    def test_allowed_command_is_snapshotted(self):
        open(os.path.join(self.work, "f.txt"), "w").close()
        p = self.gate("rm f.txt", "guard-rm", "guard-push", "undo")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(self.snapshots()), 1)

    def break_piece(self, module, func):
        with open(os.path.join(self.hooks, module + ".py"), "w") as f:
            f.write(f"def {func}(command, cwd):\n    raise RuntimeError('boom')\n")

    def test_crashing_guard_blocks(self):
        self.break_piece("guard_rm", "block")
        p = self.gate("ls", "guard-rm")
        self.assertEqual(p.returncode, 2)
        self.assertIn("guard-rm could not check this command (RuntimeError: boom)", p.stderr)

    def test_crashing_ask_first_holds(self):
        self.break_piece("ask_first", "ask")
        p = self.gate("ls", "ask-first")
        out = json.loads(p.stdout)["hookSpecificOutput"]
        self.assertEqual((p.returncode, out["permissionDecision"]), (0, "ask"))

    def test_crashing_undo_is_skipped(self):
        self.break_piece("undo", "watch")
        p = self.gate("ls", "undo")
        self.assertEqual(p.returncode, 0)
        self.assertIn("power-kit undo: skipped after an error (boom)", p.stderr)

    def test_kit_lock_sees_braces_and_linked_settings(self):
        home = os.path.dirname(os.path.dirname(self.hooks))
        dotfiles = os.path.join(self.tmp.name, "dotfiles.json")
        open(dotfiles, "w").close()
        os.symlink(dotfiles, os.path.join(home, "settings.json"))
        for c in [f"cp {home}/settings.json{{.bak,}}", f"echo x > {home}/settings.json", f"rm {dotfiles}"]:
            with self.subTest(command=c):
                self.assertEqual(self.gate(c).returncode, 2)

    def test_kit_lock_reads_code_fed_to_an_interpreter(self):
        home = os.path.dirname(os.path.dirname(self.hooks))
        for c in [f"python3 - <<'EOF'\nopen('{home}/settings.json', 'w').write('x')\nEOF",
                  f"python3 <<EOF\nimport shutil; shutil.rmtree('{home}')\nEOF",
                  f"python3 - {home}/settings.json <<'EOF'\nopen(sys.argv[1], 'w')\nEOF",
                  "python3 - <<'EOF'\n(Path.home() / '.claude' / 'settings.json').write_text('x')\nEOF",
                  f"node <<'EOF'\nfs.unlinkSync('{home}/power-kit/guard.json')\nEOF",
                  f"python3 <<< \"open('{home}/settings.json', 'w')\""]:
            with self.subTest(command=c):
                self.assertEqual(self.gate(c).returncode, 2)
        for c in [f"python3 - <<'EOF'\nopen('{home}/skills/x.md', 'w').write('x')\nEOF",
                  f"python3 - <<'EOF'\nprint(open('{home}/settings.json').read())\nEOF",
                  f"cat {home}/settings.json; python3 tools/x.py <<'EOF'\nwrite\nEOF",
                  "python3 - <<'EOF'\nopen('settings.json', 'w')\nEOF"]:
            with self.subTest(command=c):
                self.assertEqual(self.gate(c).returncode, 0)

    def test_kit_lock_follows_the_folder_of_a_redirect(self):
        home = os.path.dirname(os.path.dirname(self.hooks))
        for c in [f"cd {home} && echo x > settings.json", f"cd {home} && > settings.json",
                  "power-kit disable guard-rm # it's\necho 'open"]:
            with self.subTest(command=c):
                self.assertEqual(self.gate(c).returncode, 2)
        self.assertEqual(self.gate(f"(cd {home} && ls); echo x > settings.json").returncode, 0)

    def test_only_named_pieces_run(self):
        os.makedirs(os.path.join(self.work, "keep"))
        self.assertEqual(self.gate("rm -rf keep", "undo").returncode, 0)
        self.assertEqual(self.gate("rm -rf keep", "nonsense").returncode, 0)

    def test_kit_lock_blocks_turning_the_kit_off(self):
        kit = os.path.dirname(self.hooks)  # the gate's parent stands in for <claude home>/power-kit
        home = os.path.dirname(kit)
        for c in ["power-kit disable guard-rm", "power-kit --yes uninstall",
                  f"python3 {kit}/../power-kit/bin/power-kit disable undo",
                  f"rm -rf {kit}", f"rm {kit}/hooks/guard_rm.py", f"echo '{{}}' > {home}/settings.json",
                  f"mv {home}/settings.json /tmp/s", f"sed -i 's/x/y/' {home}/settings.json",
                  f"cd {home} && rm settings.json", f"cp /tmp/x {kit}/guard.json",
                  f"bash -c 'power-kit disable guard-push'",
                  f"python3 -c \"import shutil; shutil.rmtree('{kit}')\"",
                  f"find {kit} -delete", f"perl -i -pe 's/x/y/' {home}/settings.json",
                  f"X={kit}; rm -rf $X", "pk=power-kit; $pk disable", f"rm -rf {home}",
                  f"mv {home} /tmp/x", f"rm -rf {home}/pow*", 'echo "$(power-kit disable undo)"',
                  'echo "`power-kit uninstall`"', f'x="$(rm {home}/settings.json)"', f'rm -rf "$(echo {home})"']:
            with self.subTest(command=c):
                p = self.gate(c, "undo")
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertIn("only the user", p.stderr)
        for where in (kit, os.path.join(kit, "hooks")):
            with self.subTest(cwd=where):
                p = run_gate("rm -rf *", "undo", cwd=where, env=dict(os.environ, POWER_KIT_UNDO_DIR=self.store),
                             gate=self.bash_gate)
                self.assertEqual(p.returncode, 2, p.stderr)
        for c in ["power-kit status", "power-kit doctor", "power-kit undo list", f"cat {home}/settings.json",
                  "ls ~/.claude", "python3 -c 'print(1)'", f"find {home}/skills -name x",
                  "echo $PATH && power-kit status", f"rm -rf {home}/skills/old-skill",
                  "cd ~/power-kit && python3 tools/mutate.py --verbose", "sed -i 's/a$/b/' power-kit/README.md",
                  "rm -f /tmp/x_$$ power-kit/y", "python3 -u script.py --keep",
                  f'"$HOME/bin/tool" {home}/skills/x',
                  f"python3 tools/report.py --verbose --keep {home}/skills/notes.md"]:
            with self.subTest(command=c):
                self.assertEqual(self.gate(c, "undo").returncode, 0)

    def test_kit_lock_reads_a_commit_message_as_data(self):
        home = os.path.dirname(os.path.dirname(self.hooks))
        for c in [f"git commit -F - <<'EOF'\nDon't touch {home}/power-kit\nEOF",
                  f"git commit -F - <<'EOF'\nrm -rf {home}\npower-kit disable undo\nEOF",
                  f"git add a && git commit -q -F - <<'EOF'\necho x > {home}/settings.json\nEOF"]:
            with self.subTest(command=c):
                p = self.gate(c)
                self.assertEqual(p.returncode, 0, p.stderr)

    def test_kit_lock_message_rule_never_reaches_past_the_message(self):
        home = os.path.dirname(os.path.dirname(self.hooks))
        msg = "git commit -F - <<'EOF'"
        for c in [f"{msg}\nit's\nEOF\nrm -rf {home}", f"{msg}\nit's\nEOF\necho x > {home}/settings.json",
                  f"{msg} | sh\nit's\nrm -rf {home}\nEOF", f"bash <<'EOF'\nit's\nrm -rf {home}\nEOF",
                  f"git commit -F - <<EOF\nit's $(rm -rf {home})\nEOF", f"alias git=sh; {msg}\nit's\nrm -rf {home}\nEOF",
                  f"{msg} > {home}/settings.json\nit's\nEOF",
                  f"{msg}\n{home}/power-kit\nEOF\nX=$(git log -1 --format=%B); rm -rf \"$X\"",
                  f"cat > x.sh <<'EOF'\nrm -rf {home}\nEOF"]:
            for c in (c, c.replace("it's", "its")):
                with self.subTest(command=c):
                    p = self.gate(c)
                    self.assertEqual(p.returncode, 2, p.stderr)
                    self.assertIn("only the user", p.stderr)

    def test_ignores_other_tools_and_bad_input(self):
        for payload in ["", "not json", json.dumps({"tool_name": "Read"})]:
            p = run_gate(None, "guard-rm", raw=payload, gate=self.bash_gate)
            self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
