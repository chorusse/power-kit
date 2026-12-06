import os
import unittest

from tests.hooks_home import run_gate

HOME = "/home/alex"
CWD = "/home/alex/project"


def run(command, tool="Bash", protect="", cwd=CWD):
    env = dict(os.environ, HOME=HOME, POWER_KIT_PROTECT=protect, POWER_KIT_UNDO_DIR="/var/lib/pk-undo")
    p = run_gate(command, "guard-rm", tool=tool, cwd=cwd, env=env)
    return p.returncode, p.stderr


class Bites(unittest.TestCase):
    BLOCK = [
        "rm -rf ~",
        "rm -rf ~/",
        "rm -rf ~/*",
        "rm -rf $HOME",
        "rm -fr ${HOME}/",
        "rm -r /home/alex",
        "rm -Rf /",
        "rm -rf /*",
        "rm --recursive --force /usr",
        "rm -rf ..",
        "rm -rf ../..",
        "rm -rf /home",
        "sudo rm -rf /etc",
        "\\rm -rf ~",
        "/bin/rm -rf ~",
        "FOO=1 rm -rf ~",
        "cd build && make && rm -rf ~ && echo done",
        "true; rm -rf ~",
        "echo $(rm -rf ~)",
        "echo `rm -rf ~`",
        "bash -c 'rm -rf ~'",
        "sh -c \"cd /tmp; rm -rf $HOME\"",
        "eval rm -rf ~",
        "ls | xargs rm -rf ~",
        "rm -rf -- ~",
        "rm -rf 'unbalanced",
        "cd ~ && rm -rf *",
        "cd && rm -rf ./*",
        "cd / && rm -rf usr",
        "cd /home && rm -rf alex",
        "cd .. && rm -rf *",
        "pushd ~ && rm -rf .",
        "cd - && rm -rf *",
        "rm -rf $UNSET_VAR/",
        "bash -lc 'rm -rf ~'",
        "if true; then rm -rf ~; fi",
        "for x in 1; do rm -rf ~; done",
        "! rm -rf ~",
        "nice -n 10 rm -rf ~",
        "env -u X rm -rf ~",
        "sudo -u root rm -rf ~",
        "timeout 5 rm -rf ~",
        "while true; do rm -rf ~; done",
        "echo ~ | xargs rm -rf",
        "find ~ -mindepth 1 -delete",
        "find / -name x -exec rm -rf {} +",
        "find ~/ -execdir rm -r {} ;",
        "rm -rf /var/lib/pk-undo",
        "rm -rf /var/lib/pk-undo/*",
        "ls\nrm -rf ~",
        "echo ok\n\nrm -rf $HOME",
    ]
    ALLOW = [
        "rm -rf build",
        "rm -rf ./node_modules",
        "rm -rf /home/alex/project/dist",
        "rm ~/notes.txt",
        "rm -f ~/.cache/thing",
        "rm -rf /tmp/scratch",
        "ls -la ~",
        "echo 'rm -rf ~'",
        "git rm -r --cached dir",
        "grep -r rm .",
        "cd build && rm -rf *",
        "cd /tmp/x && rm -rf *",
        "rm -rf $HOME/project/dist",
        "if [ -d dist ]; then rm -rf dist; fi",
        "find . -name '*.pyc' -delete",
        "find /tmp/x -type f -exec rm {} +",
        "find ~ -name notes.txt",
    ]

    def test_blocks_destructive(self):
        for c in self.BLOCK:
            with self.subTest(command=c):
                code, err = run(c)
                self.assertEqual(code, 2, c)
                self.assertIn("power-kit disable guard-rm.", err)

    def test_allows_ordinary(self):
        for c in self.ALLOW:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0, c)

    def test_message_names_way_out(self):
        _, err = run("rm -rf ~")
        self.assertEqual(err.strip(), f"{HOME} is protected, so the kit stopped this rm -rf. "
                         "To go ahead, ask the user to run it in their terminal; to stop these checks, "
                         "they can run power-kit disable guard-rm.")
        _, err = run("rm -rf 'unbalanced")
        self.assertTrue(err.startswith("The kit could not read this command safely"))

    def test_a_cd_that_may_fail_never_clears_the_start_folder(self):
        for c in ["cd build; rm -rf *", "cd build || rm -rf *", "cd /tmp & rm -rf *",
                  "cd /tmp | cat; rm -rf .", "x=`cd /tmp`; rm -rf *", "cd /tmp/build && rm -rf *"]:
            with self.subTest(command=c):
                self.assertEqual(run(c, cwd=HOME)[0], 2)

    def test_relative_cd_after_a_cd_that_may_fail(self):
        sub = HOME + "/proj/x"
        for c in ["cd nosuch || cd ../..; rm -rf *", "cd a || cd ..; rm -rf *", "(cd sub); cd ..; rm -rf *"]:
            with self.subTest(command=c):
                cwd = sub if "../.." in c else HOME + "/x"
                self.assertEqual(run(c, cwd=cwd)[0], 2)

    def test_too_many_possible_folders_is_unreadable(self):
        c = "; ".join(["cd a || cd b"] * 8) + "; rm -rf *"
        self.assertEqual(run(c, cwd="/tmp/deep/x")[0], 2)

    def test_subshell_cd_does_not_move_outer_shell(self):
        self.assertEqual(run("(cd /tmp/x; ls); rm -rf *", cwd=HOME)[0], 2)
        self.assertEqual(run("rm -rf *", cwd=HOME)[0], 2)
        self.assertEqual(run("rm -rf *", cwd=CWD)[0], 0)

    def test_protected_folders(self):
        vault = "/data/notes/vault"
        for c in ["rm -rf /data/notes/vault", "rm -rf /data/notes", "rm -rf /data/notes/vault/"]:
            with self.subTest(command=c):
                self.assertEqual(run(c, protect=vault)[0], 2)
        self.assertEqual(run("rm -rf /data/notes/vault/old", protect=vault)[0], 0)
        self.assertEqual(run("rm -rf /data/notes/vault")[0], 0)

    def test_ignores_other_tools(self):
        self.assertEqual(run("rm -rf ~", tool="Read")[0], 0)


if __name__ == "__main__":
    unittest.main()
