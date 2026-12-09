import os
import time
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

    def test_substitution_in_double_quotes_blocked(self):
        for c in ['echo "$(rm -rf ~)"', 'echo "`rm -rf ~`"', 'x="$(rm -rf ~)"', 'rm -rf "$(echo ~)"', 'rm -rf "`echo ~`"',
                  'rm -rf "$(echo ~)/"', "rm -rf build $(echo ~)", "rm -rf build/`x`", 'echo "${x:-$(rm -rf ~)}"',
                  'echo "$(echo "$(rm -rf ~)")"', 'echo "$(cd "/x y" && rm -rf ~)"', "bash -c 'echo \"$(rm -rf ~)\"'",
                  "bash -c 'echo \"`rm -rf ~`\"'", 'echo "$(b "c)" && rm -rf ~)"', 'cd "$(x)" && rm -rf *',
                  'echo "$(case x in x) rm -rf ~;; esac)"', 'echo "$(cat <<EOF\n$(rm -rf ~)\nEOF\n)"',
                  'echo "$(cat <<\'EOF\'\nx\nEOF\nrm -rf ~)"', 'sh -c "$(cat <<\'EOF\'\nrm -rf ~\nEOF\n)"',
                  'eval "$(cat <<\'EOF\'\nrm -rf ~\nEOF\n)"', 'find "$(echo ~)" -delete', 'echo "$(find ~ -delete)"',
                  'git commit -m "$(rm -rf ~)"', 'echo "$(git log)" "$(rm -rf ~)"']:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2, c)

    def test_nesting_too_deep_to_read_blocked(self):
        deep = 'echo "$(' * 1500 + "x" + ')"' * 1500
        for c in [deep + "; rm -rf ~", deep.replace("x", "rm -rf ~"), "eval " * 1200 + "rm -rf ~"]:
            code, err = run(c)
            self.assertEqual(code, 2, err[:200])
            self.assertIn("could not read this command safely", err)

    def test_harmless_substitution_in_double_quotes_allowed(self):
        for c in ['echo "$(date)"', 'echo "$(rm -rf build)"', "echo '$(rm -rf ~)'", 'echo "\\$(rm -rf ~)"',
                  'git commit -m "$(cat <<\'EOF\'\nDon\'t rm -rf ~\nrm -rf ~\nEOF\n)"', 'echo "$((1 + 2))" && rm -rf build',
                  'cp "$(which x)" . && rm -rf build', "x=`date`; rm -rf build", "sh -c 'echo `date`; rm -rf build'"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0, c)

    def test_commit_message_is_data(self):
        for c in ["git commit -F - <<'EOF'\nrm -rf ~\nEOF", "git commit -F - <<'EOF'\nit's why\nrm -rf ~\nEOF",
                  "cd . && git add a.py && git commit -q -F - <<'EOF'\nStop rm\nfind / -delete\nEOF",
                  "git tag -a v1 -F - <<\"EOF\"\nrm -rf /\nEOF"]:
            with self.subTest(command=c):
                code, err = run(c)
                self.assertEqual(code, 0, err)

    def test_message_rule_never_hides_a_delete(self):
        for c in ["git commit -F - <<EOF\nit's $(rm -rf ~)\nEOF", "git commit -F - <<'EOF' > >(sh)\nit's\nrm -rf ~\nEOF",
                  "git commit -F - <<'EOF' | sh\nit's\nrm -rf ~\nEOF", "bash <<'EOF'\nrm -rf ~ # it's\nEOF",
                  "echo git commit -F - <<'EOF'\nit's\nEOF\nrm -rf ~", "git commit -F - <<'EOF'\nit's\nEOF\nrm -rf ~",
                  "echo ${x:-a; git commit -F - <<'EOF'\n}; rm -rf ~; echo ${x:-\nEOF\n} # it's",
                  "git(){ sh; }; git commit -F - <<'EOF'\nit's\nrm -rf ~\nEOF",
                  "alias git=sh; git commit -F - <<'EOF'\nit's\nrm -rf ~\nEOF",
                  "PATH=/tmp/x:$PATH git commit -F - <<'EOF'\nit's\nrm -rf ~\nEOF",
                  "git -c core.editor=sh commit -F - <<'EOF'\nit's\nrm -rf ~\nEOF",
                  "echo hi\ngit commit -F - <<'EOF'\nit's\nrm -rf ~\nEOF",
                  "cd . && exec git commit -F - <<'EOF'\nit's\nrm -rf ~\nEOF",
                  "cat > x.sh <<'EOF'\nrm -rf ~\nEOF"]:
            for c in (c, c.replace("it's", "its")):
                with self.subTest(command=c):
                    self.assertEqual(run(c)[0], 2, c)

    def test_one_command_stays_one_command(self):
        for c in ["rm -rf build \\\n  ~", "rm \\\n -rf \\\n ~", "r\\\nm -rf ~", "find ~ \\( -name a -o -name b \\) -delete",
                  "rm -rf '' ~", "rm -rf \\; ~", "rm -rf $(echo x) ~", "rm 2>/dev/null -rf ~", "rm -rf ~ >/dev/null 2>&1"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)
        for c in ["rm -rf build \\\n  dist", "rm -rf build 2>/dev/null", "rm -rf '' build"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)

    def test_quotes_in_prose_never_hide_a_delete(self):
        for c in ["# don't worry\nrm -rf ~\n# that's all", "cat > a <<'A'\ndon't\nA\nrm -rf ~\ncat > b <<'B'\nit's\nB",
                  "python3 - <<'A'\n# don't\nA\nrm -rf ~\npython3 - <<'B'\n# it's\nB", "# ends in \\\nrm -rf ~",
                  "echo \"$(grep \"don't\" f)\"; rm -rf ~; echo \"it's\"", "cat > x.sh <<'A'\n# don't\nrm -rf ~\n# it's\nA",
                  "echo \"a\n\nb #1\"; rm -rf ~; echo \"c\n\nd #2\"", "bash <<< 'rm -rf ~'", "echo $(( $(rm -rf ~) ))",
                  "cat <<EOF\n'$(rm -rf ~)'\nEOF", "diff <(rm -rf ~) x", "echo ${x:-$(rm -rf ~)}",
                  "cat <<-EOF\n\tx\n\tEOF\nrm -rf ~"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)
        for c in ["# don't\nrm -rf build\n# it's", "cat > a <<'A'\ndon't\nA\nrm -rf build"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)

    def test_other_spellings_of_a_home_delete_blocked(self):
        for c in ["ls -d ~/* | xargs -I{} rm -rf {}", "ls | xargs -I % rm -rf %", "ls | xargs --replace rm -rf {}",
                  "ls | xargs -i rm -rf {}", "find -L ~ -delete", "find -H -O3 ~ -delete", "find -D stat ~ -delete",
                  "find ~ -exec sh -c 'rm -rf \"$1\"' _ {} \\;", "find ~ -exec sudo rm -rf {} +", "sudo --user root rm -rf ~",
                  "time -p rm -rf ~", "nice --adjustment 5 rm -rf ~", "timeout --signal KILL 5 rm -rf ~"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)
        for c in ["find -L build -delete", "ls | xargs -I{} rm -f {}", "find . -exec sh -c 'echo $1' _ {} \\;"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)

    def test_braces_expand_before_the_check(self):
        for c in ["rm -rf ~/{,x}", "rm -rf /{etc,var}", "rm -rf /{tmp/x,{usr,y}}", "rm -rf /tmp/x{,/../..}", "r{m,} -rf ~",
                  "rm -rf {1..9999} ~"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)
        self.assertEqual(run("rm -rf ~/{notes,old}", protect=HOME + "/notes")[0], 2)
        for c in ["rm -rf build/{a,b}", "rm -rf '/{etc,var}'", "rm -rf x{1..3}", "git stash drop stash@{0} && rm -rf build",
                  "rm -rf {}"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)

    def test_a_big_brace_range_beside_a_harmless_rm_allowed(self):
        self.assertEqual(run("rm -f x.log; for i in {1..300}; do echo $i; done")[0], 0)
        self.assertEqual(run("rm -rf x{1..100}{1..100}")[0], 2)

    def test_variable_the_line_sets_is_judged_by_its_value(self):
        for c in ["D=/tmp/x/y; rm -rf $D", 'D=/tmp/x/y && rm -rf "$D" && mkdir $D', "D=/tmp/x\nrm -rf ${D}/*",
                  "ls && D=/tmp/x && rm -rf $D", "S=/tmp/x; T=$S/site; rm -rf $T/a", "D=/tmp/x; cd $D && rm -rf *",
                  "D=build; rm -rf $D", "D=/tmp/x; for i in 1 2; do rm -rf $D/$D; done"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)

    def test_variable_that_may_hold_something_else_blocked(self):
        for c in ["D=~; rm -rf $D", "D=/; rm -rf $D", "D=/home; S=$D/alex; rm -rf $S", "D=; rm -rf $D/*", 'D="/tmp/a /"; rm -rf $D',
                  "D='/tmp/a *'; rm -rf $D", "ls && D=/tmp/x; rm -rf $D/*", "ls || D=/tmp/x; rm -rf $D/*", "D=/tmp/x | ls; rm -rf $D/*",
                  "D=/tmp/x & rm -rf $D/*", "(D=/tmp/x); rm -rf $D/*", "(ls; D=/tmp/x; ls); rm -rf $D/*", "if ls\nthen\nD=/tmp/x\nfi\nrm -rf $D/*",
                  "ls && time {\nD=/tmp/x\n}\nrm -rf $D/*", "f() {\nD=/tmp/x\n}\nrm -rf $D/*", "rm -rf $D/*; D=/tmp/x",
                  "D=/tmp/x; D=/; rm -rf $D", "D=/tmp/x; read D; rm -rf $D", "D=/tmp/x; unset D; rm -rf $D/*",
                  "D=/tmp/x; for D in / ~; do rm -rf $D; done", "D=/tmp/x; D+=/../..; rm -rf $D", "D=/tmp/x; ((D=1)); rm -rf /$D",
                  "D=/tmp/x; eval \"$E\"; rm -rf $D", "D=/tmp/x; source ./env; rm -rf $D", "D=/tmp/x; . ./env; rm -rf $D",
                  "IFS=/; D=/tmp/x; rm -rf $D", "D=/tmp/x; bash -c 'rm -rf $D/*'", "D=/tmp/x; bash <<'EOF'\nrm -rf $D/*\nEOF",
                  "D=/tmp/x rm -rf $D/*", "PWD=/tmp/x; cd ~; rm -rf ${PWD%y}", "D=$(echo /); rm -rf $D", "UID=/srv/x; rm -rf $UID"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)

    def test_tilde_forms_only_bash_knows_blocked(self):
        for c in ["rm -rf ~alex", "rm -rf ~+", "D=~root; rm -rf $D", "D=~root; rm -rf /$D", "D=~+/..; rm -rf $D", 'cd "$X"; rm -rf ~alex',
                  "D=~root; cd $D; rm -rf *", "cd ~root && rm -rf *"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)
        for c in ["rm -rf ./~x", "rm -rf build~", "D=~/project/dist; rm -rf $D"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)

    def test_a_doubled_slash_hides_nothing(self):
        for c in ["rm -rf //home/alex", "D=~; rm -rf /$D", "rm -rf //etc"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)

    def test_plain_name_is_safe_after_any_cd(self):
        for c in ['cd "$(git rev-parse --show-toplevel)" && rm -rf node_modules', "cd - && rm -rf build/out", 'cd "$X" && rm -rf dist/*',
                  "popd; rm -rf ./build"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)
        for c in ['cd "$X" && rm -rf .', 'cd "$X" && rm -rf ..', 'cd "$X" && rm -rf *', 'cd "$X" && rm -rf a/../..', 'cd "$X" && rm -rf usr',
                  'cd "$X" && rm -rf alex', 'cd "$X" && rm -rf */cache', 'cd "$X" && rm -rf home/alex', 'cd "$X" && rm -rf .claude']:
            with self.subTest(command=c):
                self.assertEqual(run(c, protect=HOME + "/.claude")[0], 2)
        for c in ['cd "$X" && rm -rf notes', 'cd "$X" && rm -rf data/notes', 'cd "$X" && rm -rf notes/vault']:
            with self.subTest(command=c):
                self.assertEqual(run(c, protect="/data/notes/vault")[0], 2)

    def test_what_find_or_xargs_feeds_an_rm_is_judged(self):
        for c in ["find ~ -type f | xargs rm -f", "find ~ -type f | grep x | xargs -0 rm", "(find ~) | xargs rm -f",
                  "find ~ | xargs -I{} sh -c 'rm -f {}'", "ls -d ~/* | xargs -I{} sh -c 'rm -rf {}'",
                  "ls -d ~/* | xargs -I{} bash -c 'cd {} && rm -rf *'", "find ~ -exec sh -c 'rm -rf {}' \\;",
                  "find ~ -exec sh -c 'echo; rm {}' \\;"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)
        for c in ["find build -type f | xargs rm -f", "ls | xargs rm -f", "find ~ | head; ls | xargs rm -f",
                  "find ~ -name x | xargs grep y", "find build -exec sh -c 'rm {}' \\;", "find ~ -name x | xargs -I{} sh -c 'wc {}'"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 0)

    def test_delete_in_a_one_line_function_blocked(self):
        self.assertEqual(run("function f { rm -rf ~; }; f")[0], 2)
        self.assertEqual(run("function f { rm -rf build; }; f")[0], 0)

    def test_pwd_is_where_the_cd_went(self):
        for c in ['cd ~ && rm -rf "$PWD"/*', "cd ~ && rm -rf ${PWD}"]:
            with self.subTest(command=c):
                self.assertEqual(run(c)[0], 2)

    def test_many_cds_stay_quick(self):
        started = time.monotonic()
        self.assertEqual(run("; ".join(f"(cd d{i} && ls)" for i in range(20)))[0], 0)
        self.assertLess(time.monotonic() - started, 2)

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
