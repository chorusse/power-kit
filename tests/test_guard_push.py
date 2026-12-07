import os
import subprocess
import sys
import tempfile
import unittest

from tests.hooks_home import run_gate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE_AWS = "AKIA" + "Z" * 16
FAKE_ANTHROPIC = "sk-" + "ant-" + "x" * 30


class PushGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.remote = os.path.join(self.tmp.name, "remote.git")
        self.repo = os.path.join(self.tmp.name, "repo")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("remote", "add", "origin", self.remote)
        self.commit("README.md", "hello\n")
        self.git("push", "-q", "origin", "main")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.email=t@example.invalid",
                               "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
                              check=True, capture_output=True, text=True).stdout

    def commit(self, name, text, msg="change"):
        path = os.path.join(self.repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        self.git("add", name)
        self.git("commit", "-qm", msg)

    def run_guard(self, command, cwd=None, env=None):
        p = run_gate(command, "guard-push", cwd=cwd or self.repo, env={**os.environ, **env} if env else None)
        return p.returncode, p.stderr

    def test_clean_push_allowed(self):
        self.commit("app.py", "print('hi')\n")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)

    def test_secret_in_outgoing_commit_blocked(self):
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        code, err = self.run_guard("git push")
        self.assertEqual(code, 2)
        self.assertRegex(err.strip(), r"^commit [0-9a-f]{7} adds an AWS access key in config\.py, so the kit "
                         r"stopped this push\. Fix it, or ask the user to push from their "
                         r"terminal; they can run power-kit disable guard-push to stop these checks\.$")

    def test_each_secret_kind(self):
        kinds = {"Anthropic key": FAKE_ANTHROPIC,
                 "private key": "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
                 "GitHub token": "ghp_" + "a" * 36,
                 "Slack token": "xoxb-" + "1" * 12,
                 "Google API key": "AIza" + "b" * 35}
        for label, value in kinds.items():
            with self.subTest(label=label):
                self.commit(f"{label.replace(' ', '_')}.txt", value + "\n")
                code, err = self.run_guard("git push origin main")
                self.assertEqual(code, 2)
                self.assertIn(label, err)
                self.git("reset", "-q", "--hard", "HEAD~1")

    def test_secret_buried_under_later_commits(self):
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n", "add config")
        self.commit("config.py", "KEY = None\n", "remove key")
        code, err = self.run_guard("git push origin main")
        self.assertEqual(code, 2)
        self.assertIn("AWS access key in config.py", err)

    def test_secret_file_blocked(self):
        self.commit(".env", "PASSWORD=hunter2\n")
        code, err = self.run_guard("git push origin main")
        self.assertEqual(code, 2)
        self.assertIn("adds .env", err)

    def test_empty_and_binary_secret_files(self):
        self.commit(".env", "")
        with open(os.path.join(self.repo, "cert.p12"), "wb") as f:
            f.write(bytes(range(256)))
        self.git("add", "cert.p12")
        self.git("commit", "-qm", "binary")
        code, err = self.run_guard("git push origin main")
        self.assertEqual(code, 2)
        self.assertIn("adds .env", err)
        self.assertIn("adds cert.p12", err)

    def test_already_pushed_secret_not_reflagged(self):
        self.commit("old.py", f"KEY = '{FAKE_AWS}'\n")
        self.git("push", "-q", "origin", "main")
        self.commit("new.py", "x = 1\n")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)

    def test_new_branch_scanned_against_remote_refs(self):
        self.git("checkout", "-qb", "feature")
        self.commit("f.py", f"KEY = '{FAKE_AWS}'\n")
        self.assertEqual(self.run_guard("git push -u origin feature")[0], 2)

    def test_allow_marker(self):
        self.commit("docs.md", f"example: {FAKE_AWS}  # powerkit:allow-secret\n")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)

    def test_force_push_to_protected_branch(self):
        for c in ["git push --force origin main", "git push -f", "git push origin +main",
                  "git push -fu origin main"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 2)
        self.git("checkout", "-qb", "feature")
        self.assertEqual(self.run_guard("git push --force origin feature")[0], 0)
        self.git("checkout", "-q", "main")
        self.assertEqual(self.run_guard("git push --force-with-lease origin main")[0], 0)

    def test_delete_mirror_and_head_forms(self):
        for c in ["git push origin --delete main", "git push origin -d main", "git push origin :main",
                  "git push --mirror origin", "git push -f origin HEAD", "git push --force origin HEAD:main"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 2)
        self.git("checkout", "-qb", "feature")
        self.assertEqual(self.run_guard("git push origin --delete feature")[0], 0)

    def test_all_and_tags_scan_every_ref_they_send(self):
        self.git("checkout", "-qb", "feature")
        self.commit("f.py", f"KEY = '{FAKE_AWS}'\n")
        self.git("tag", "v1")
        self.git("checkout", "-q", "main")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)
        self.assertEqual(self.run_guard("git push --all origin")[0], 2)
        self.assertEqual(self.run_guard("git push --tags origin")[0], 2)

    def test_secret_in_a_commit_message_blocked(self):
        self.commit("a.py", "x = 1\n", f"set the key to {FAKE_ANTHROPIC}")
        code, err = self.run_guard("git push origin main")
        self.assertEqual(code, 2)
        self.assertRegex(err, r"^the message of commit [0-9a-f]{7} holds an Anthropic key")
        self.assertIn("so the kit stopped this push", err)
        self.git("reset", "-q", "--hard", "HEAD~1")
        with open(os.path.join(self.repo, "b.py"), "w") as f:
            f.write("y = 2\n")
        self.git("add", "b.py")
        subprocess.run(["git", "-C", self.repo, "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                        "-c", "commit.gpgsign=false", "commit", "-qF", "-"],
                       input=f"Add b\n\nThe body names {FAKE_AWS} on its third line.\n", text=True, check=True)
        code, err = self.run_guard("git push")
        self.assertEqual(code, 2)
        self.assertIn("holds an AWS access key", err)

    def test_message_already_on_the_remote_not_reflagged(self):
        self.commit("a.py", "x = 1\n", f"key {FAKE_AWS}")
        self.git("push", "-q", "origin", "main")
        self.commit("b.py", "y = 1\n")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)

    def test_allow_marker_in_a_message(self):
        self.commit("a.py", "x = 1\n", f"example {FAKE_AWS} powerkit:allow-secret")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)

    def test_secret_in_an_annotated_tag_blocked(self):
        self.git("push", "-q", "origin", "main")
        self.git("tag", "-a", "v1", "-m", f"release, token {FAKE_ANTHROPIC}")
        self.git("tag", "-a", "v2", "-m", "a clean release")
        self.git("tag", "light")
        for c in ["git push origin v1", "git push origin refs/tags/v1", "git push --tags origin",
                  "git push --follow-tags origin main", "git push --mirror origin"]:
            with self.subTest(command=c):
                code, err = self.run_guard(c)
                self.assertEqual(code, 2)
                self.assertIn("the message of tag v1 holds an Anthropic key", err)
        for c in ["git push origin v2", "git push origin light", "git push origin main",
                  "git push --follow-tags --no-follow-tags origin main"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 0)
        self.git("config", "push.followTags", "true")
        self.assertEqual(self.run_guard("git push origin main")[0], 2)
        self.assertEqual(self.run_guard("git push --no-follow-tags origin main")[0], 0)

    def test_follow_tags_set_outside_the_repo_config_counts_as_on(self):
        self.git("push", "-q", "origin", "main")
        self.git("tag", "-a", "v1", "-m", f"token {FAKE_ANTHROPIC}")
        for c in ["git -c push.followTags=true push origin main", "git -cpush.followtags=1 push origin main",
                  "git --config-env=push.followTags=FT push origin main",
                  "git --config-env push.followTags=FT push origin main",
                  "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=push.followTags GIT_CONFIG_VALUE_0=true git push origin main"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 2)
        self.assertEqual(self.run_guard("git push origin main", env={"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "push.followTags",
                                                              "GIT_CONFIG_VALUE_0": "false"})[0], 2)
        with open(os.path.join(self.tmp.name, "x.cfg"), "w") as f:
            f.write("[push]\n\tfollowTags = true\n")
        self.assertEqual(self.run_guard(f"git -c include.path={self.tmp.name}/x.cfg push origin main")[0], 2)
        self.assertEqual(self.run_guard("git push origin main")[0], 0)

    def test_config_env_before_push_still_read_as_a_push(self):
        self.assertEqual(self.run_guard("git --config-env core.x=X push --force origin main")[0], 2)

    def test_scan_that_cannot_finish_blocks(self):
        code, err = self.run_guard("git push origin no-such-branch")
        self.assertEqual(code, 2)
        self.assertIn("the secret scan did not finish", err)

    def test_git_timeout_blocks(self):
        sys.path.insert(0, os.path.join(ROOT, "hooks"))
        import guard_push
        real = guard_push.git

        def slow(cwd, *args):
            if args[0] == "log":
                raise subprocess.TimeoutExpired("git log", 30)
            return real(cwd, *args)
        guard_push.git = slow
        try:
            self.commit("a.py", "a = 1\n")
            message = guard_push.block("git push origin main", self.repo)
        finally:
            guard_push.git = real
        self.assertIn("the secret scan did not finish", message)

    def test_env_examples_are_not_secrets(self):
        for name in (".env.example", ".env.sample", ".env.template"):
            self.commit(name, "PASSWORD=\n")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)

    def test_configured_protected_branch(self):
        self.git("config", "powerkit.protectedBranches", "release, prod")
        self.git("checkout", "-qb", "release")
        self.assertEqual(self.run_guard("git push -f origin release")[0], 2)

    def test_required_signatures(self):
        self.commit("a.py", "a = 1\n")
        self.assertEqual(self.run_guard("git push origin main")[0], 0)
        self.git("config", "powerkit.requireSigned", "true")
        code, err = self.run_guard("git push origin main")
        self.assertEqual(code, 2)
        self.assertIn("not signed", err)

    def test_finds_the_repo_through_cd_and_dash_c(self):
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        top = self.tmp.name
        self.assertEqual(self.run_guard("cd repo && git push", cwd=top)[0], 2)
        self.assertEqual(self.run_guard(f"git -C {self.repo} push origin main", cwd=top)[0], 2)
        self.assertEqual(self.run_guard("bash -c 'cd repo; git push'", cwd=top)[0], 2)

    def test_force_push_through_a_git_alias(self):
        self.git("config", "alias.p", "push")
        self.git("config", "alias.yolo", "p --force")
        self.commit("a.txt", "a\n")
        self.assertEqual(self.run_guard("git yolo origin main")[0], 2)
        self.assertEqual(self.run_guard("git p origin main")[0], 0)

    def test_shell_alias_cannot_be_checked(self):
        self.git("config", "alias.sync", "!git push --force origin main")
        code, err = self.run_guard("git sync")
        self.assertEqual(code, 2)
        self.assertIn("shell command", err)

    def test_bare_force_push_from_a_branch_that_pushes_to_main(self):
        self.git("switch", "-qc", "feature")
        self.git("config", "branch.feature.remote", "origin")
        self.git("config", "branch.feature.merge", "refs/heads/main")
        self.git("config", "push.default", "upstream")
        self.commit("b.txt", "b\n")
        code, err = self.run_guard("git push -f")
        self.assertEqual(code, 2)
        self.assertIn("force push to main", err)

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "w") as f:
            f.write(text)

    def test_git_add_of_a_secret_file_blocked(self):
        self.write(".env", "TOKEN=abc\n")
        for command in ["git add .env", "git add -A", "git add .", "bash -c 'git add --all'", "git -C . add .env"]:
            with self.subTest(command=command):
                code, err = self.run_guard(command)
                self.assertEqual(code, 2)
                self.assertIn("it would commit .env", err)
                self.assertIn("Keep the secret in an ignored file", err)

    def test_git_add_of_a_key_blocked(self):
        self.write("config.py", f"KEY = '{FAKE_AWS}'\n")
        self.assertEqual(self.run_guard("git add config.py")[0], 2)
        self.write("README.md", f"hello\nkey {FAKE_ANTHROPIC}\n")
        code, err = self.run_guard("git add README.md")
        self.assertEqual(code, 2)
        self.assertIn("README.md gains an Anthropic key", err)

    def test_git_add_that_stages_nothing_secret_allowed(self):
        self.write(".gitignore", ".env\n")
        self.write(".env", "TOKEN=abc\n")
        self.write(".env.example", "TOKEN=\n")
        self.write("app.py", "print('hi')\n")
        for command in ["git add .", "git add -A", "git add .env.example app.py", "git add -u"]:
            with self.subTest(command=command):
                self.assertEqual(self.run_guard(command)[0], 0)

    def test_git_add_through_an_alias_blocked(self):
        self.git("config", "alias.a", "add")
        self.write(".env", "TOKEN=abc\n")
        self.assertEqual(self.run_guard("git a .env")[0], 2)

    def test_git_commit_of_staged_secrets_blocked(self):
        self.write(".env", "TOKEN=abc\n")
        self.git("add", ".env")
        code, err = self.run_guard("git commit -m wip")
        self.assertEqual(code, 2)
        self.assertIn("it would commit .env", err)

    def test_git_commit_all_scans_tracked_changes(self):
        self.write("README.md", f"hello\n{FAKE_AWS}\n")
        self.assertEqual(self.run_guard("git commit -am wip")[0], 2)
        self.assertEqual(self.run_guard("git commit -m wip")[0], 0)

    def test_git_commit_of_named_paths_scans_them(self):
        self.write("README.md", f"hello\n{FAKE_AWS}\n")
        self.assertEqual(self.run_guard("git commit -m 'update readme' README.md")[0], 2)
        self.assertEqual(self.run_guard("git commit -qm wip -- README.md")[0], 2)

    def test_allow_marker_does_not_clear_add_or_commit(self):
        """Claude is never told how to clear its own block; a marked line is the user's to commit."""
        self.write("README.md", f"hello\nexample {FAKE_AWS}  # powerkit:allow-secret\n")
        self.write("notes.txt", f"example {FAKE_AWS}  # powerkit:allow-secret\n")
        for c in ["git add README.md", "git commit -am docs", "git add notes.txt"]:
            with self.subTest(command=c):
                code, err = self.run_guard(c)
                self.assertEqual(code, 2)
                self.assertNotIn("allow-secret", err)
                self.assertIn("ask the user", err)

    def test_alias_after_global_option_still_checked(self):
        self.git("config", "alias.ci", "commit")
        self.write("config.py", f"KEY = '{FAKE_AWS}'\n")
        self.git("add", "config.py")
        for c in ["git ci -m x", "git -c core.x=1 ci -m x", "git --git-dir=.git ci -m x", "git -C . -c a.b=1 ci -m x"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 2)

    def test_stash_push_is_not_a_push(self):
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        self.assertEqual(self.run_guard("git push")[0], 2)
        self.assertEqual(self.run_guard("git stash push -m wip")[0], 0)

    def test_unparsed_git_commands_blocked(self):
        """A ' in a comment or heredoc breaks the parser; a git add, commit or push it hides is stopped."""
        self.write("config.py", f"KEY = '{FAKE_AWS}'\n")
        for c in ["git add . && git commit -F - <<EOF\nfix: don't break\nEOF", "echo ok; git commit -m $'it\\'s'"]:
            with self.subTest(command=c):
                code, err = self.run_guard(c)
                self.assertEqual(code, 2)
                self.assertIn("could not read this git command", err)
        self.assertEqual(self.run_guard("git add config.py # don't forget")[0], 2)
        self.assertEqual(self.run_guard("echo don't # it's fine")[0], 0)

    def test_comment_or_quoted_hash_cannot_hide_a_push(self):
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        for c in ["git push origin main # it's done", 'echo " #"; git push origin main # it\'s',
                  "cat <<EOF | bash\ngit push origin main\nEOF\necho it's",
                  "cat <<EOF | python3 -c x\ngit push origin main\nEOF\necho it's",
                  "cat <<EOF\n$(git push --force origin main)\nit's\nEOF", "cat <<EOF\n`git push origin main`\nEOF\necho it's",
                  "echo 'cat <<EOF'\ngit push origin main\nEOF\necho it's",
                  "cat x; python3 <<EOF\nos.system('git push origin main')  # it's\nEOF",
                  "cat <<EOF | bash\ngit push origin main\nit's\nEOF",
                  'echo "\\" #"; git push origin main # it\'s',
                  "cat <<E\"O\"F\nit's\nEOF\ngit push origin main",
                  "cat <<'EOF' > >(sh)\ndon't\ngit push --force origin main\nEOF",
                  "echo ${x:- #foo}; git push origin main\n# it's",
                  "# it's\ncat <<EOF \\\n| sh\ngit push origin main\nEOF",
                  "cat <<EOF \\\n ; git push origin main\nit's\nEOF",
                  "echo it's\ng\\it p\\ush origin main", "g''it pu''sh -f origin HEAD:main\necho it's",
                  "cat <<'EOF' > >(sh)\ng''it pu''sh -f origin HEAD:main\nEOF\n# it's",
                  "cat x$[1<<EOF]\ng''it pu''sh origin main\n# it's\nEOF"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 2)

    def test_prose_that_mentions_git_is_not_blocked(self):
        """A false-block fix: a doc heredoc or a comment with a ' is prose, not a git command."""
        for c in ["cat > CONTRIBUTING.md <<EOF\nDon't forget the tests\nEOF", "git add README.md # it's done",
                  "tee notes.md <<'EOF'\nit's `make` day\nEOF",
                  "git commit -m \"$(cat <<'EOF'\nFix the parser's edge case\nEOF\n)\""]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 0)

    def test_push_in_or_after_a_substitution_blocked(self):
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        for c in ['echo "$(git push origin main)"', 'echo "`git push origin main`"', 'x="$(cd . && git push origin main)"',
                  'cd "$(git rev-parse --show-toplevel)" && git push origin main',
                  "cd $(git rev-parse --show-toplevel) && git push origin main",
                  'git -C "$(git rev-parse --show-toplevel)" push origin main', "git push origin $(echo)"]:
            with self.subTest(command=c):
                code, err = self.run_guard(c)
                self.assertEqual(code, 2, err)
                self.assertIn("AWS", err)

    def test_stage_in_or_before_a_substitution_blocked(self):
        self.write("config.py", f"KEY = '{FAKE_AWS}'\n")
        for c in ['echo "$(git add config.py)"', "git add . $(echo)", "git add config.py `echo`"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 2)

    def test_commit_message_heredoc_is_data(self):
        """Claude writes commits as git commit -F - <<'EOF'; a ' in the message must not block the commit.
        Measured 12-03: 118 such commits in 30 days of one box's sessions were blocked as unparsed."""
        self.write("README.md", "hello\n")
        for c in ["git add README.md && git commit -q -F - <<'EOF'\nDon't git push before review\nEOF",
                  "cd . && git add README.md && git commit -F - <<'EOF'\nDan's add, commit and push notes\nEOF",
                  "git tag -a v1 -F - <<\"EOF\"\nit's the release\nEOF"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 0, self.run_guard(c)[1])
        self.write("config.py", f"KEY = '{FAKE_AWS}'\n")
        code, err = self.run_guard("git add . && git commit -F - <<'EOF'\ndon't leak it\nEOF")
        self.assertEqual(code, 2)  # the add is still read and checked
        self.assertNotIn("could not read", err)

    def test_message_rule_never_reaches_past_the_message(self):
        """Only the body of a quoted heredoc that git reads as a message is dropped; anything that
        could run it, or anything after it, is still read or judged whole."""
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        for c in ["git commit -F - <<EOF\nit's $(git push --force origin main)\nEOF",
                  "git commit -F - <<'EOF' > >(sh)\ngit push --force origin main\nit's\nEOF",
                  "git commit -F - <<'EOF' | sh\ngit push --force origin main\nit's\nEOF",
                  "bash <<'EOF'\ngit push --force origin main # it's\nEOF",
                  "echo git commit -F - <<'EOF'\nit's\nEOF\ngit push --force origin main",
                  "git commit -F - <<'EOF'\nit's\nEOF\ngit push --force origin main",
                  "git commit -F - <<'EOF'\nit's\nEOF\ng''it pu''sh -f origin HEAD:main",
                  # review squad 12-03: text before the commit can change what bash reads, or what git is
                  "echo ${x:-a; git commit -F - <<'EOF'\n}; git push --force origin main; echo ${x:-\nEOF\n} # it's",
                  "git(){ sh; }; git commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF",
                  "function git { sh; }; git commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF",
                  "PATH=/tmp/x:$PATH git commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF",
                  "git -c alias.x=y -c core.editor=sh commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF",
                  "alias git=sh; git commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF",
                  "echo hi\ngit commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF",
                  "cd $(mktemp -d) && git commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF",
                  "cd . && exec git commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF"]:
            # each again without the ', so the line also reads whole: the message is dropped before tokenising
            for c in (c, c.replace("it's", "its")):
                with self.subTest(command=c):
                    self.assertEqual(self.run_guard(c)[0], 2)

    def test_message_without_an_apostrophe_is_data(self):
        """A message line that starts with a git command is data whether or not shlex can read the whole line."""
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        self.write("README.md", "hello\n")
        for c in ["git commit -F - <<'EOF'\ngit push --force origin main\nEOF",
                  "git add README.md && git commit -q -F - <<'EOF'\ngit push origin main\nEOF"]:
            with self.subTest(command=c):
                code, err = self.run_guard(c)
                self.assertEqual(code, 0, err)

    def test_message_rule_off_when_path_has_a_relative_entry(self):
        """With . or an empty entry on PATH, `cd evil && git commit` could run ./git, which reads stdin."""
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        c = "cd . && git commit -F - <<'EOF'\nit's\ngit push --force origin main\nEOF"
        self.assertEqual(self.run_guard(c, env={"PATH": "." + os.pathsep + os.environ["PATH"]})[0], 2)

    def test_prose_naming_git_is_judged_whole(self):
        """What the stripper removes is never trusted if it names git: a misreading costs a block, not a bypass."""
        for c in ["cat > CONTRIBUTING.md <<EOF\nDon't forget to git add your changes\nEOF",
                  "tee notes.md <<'EOF'\nit's git push day\nEOF"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 2)

    def test_ignores_everything_else(self):
        self.commit("config.py", f"KEY = '{FAKE_AWS}'\n")
        for c in ["git status", "git log -p", "echo git push", "ls"]:
            with self.subTest(command=c):
                self.assertEqual(self.run_guard(c)[0], 0)
        self.assertEqual(self.run_guard("git push", cwd=self.tmp.name)[0], 0)


if __name__ == "__main__":
    unittest.main()
