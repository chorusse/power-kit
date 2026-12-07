import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import release  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                           *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class Release(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name, "repo")
        self.out = pathlib.Path(self.tmp.name, "out")
        files = {
            ".release-exclude": "NOTES.md\nprivate/\ntools/offlimits.txt\n",
            "tools/offlimits.txt": "\\bsecretcorp\\b\n",
            "NOTES.md": "secretcorp plans\n",
            "private/x.txt": "secretcorp\n",
            "README.md": "A kit.\n",
            "hooks/a.py": "x = 1\n",
        }
        for rel, text in files.items():
            p = self.repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        git(self.repo, "init", "-q")
        self.commit()

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "secretcorp history")

    def test_clean_tree_drops_internal_files_and_gets_one_fresh_commit(self):
        code, problems = release.build(self.repo, self.out, "Studio <hi@example.com>")
        self.assertEqual((code, problems), (0, []))
        kept = git(self.out, "ls-files").split()
        self.assertEqual(kept, ["README.md", "hooks/a.py"])
        log = git(self.out, "log", "--format=%an <%ae> %s")
        self.assertEqual(log.strip(), "Studio <hi@example.com> power-kit")

    def test_coauthor_goes_on_the_one_commit(self):
        code, _ = release.build(self.repo, self.out, "Studio <hi@example.com>", coauthor="Helper <h@example.com>")
        self.assertEqual(code, 0)
        body = git(self.out, "log", "--format=%B").strip()
        self.assertEqual(body, "power-kit\n\nCo-Authored-By: Helper <h@example.com>")

    def test_private_string_in_a_kept_file_refuses_the_tree(self):
        (self.repo / "hooks/a.py").write_text("# from secretcorp\n")
        self.commit()
        code, problems = release.build(self.repo, self.out, "Studio <hi@example.com>")
        self.assertEqual(code, 1)
        self.assertEqual(problems, ["hooks/a.py:1: \\bsecretcorp\\b"])
        self.assertFalse((self.out / ".git").exists())

    def test_naming_an_excluded_file_refuses_the_tree(self):
        (self.repo / "README.md").write_text("The laws are in NOTES.md.\n")
        self.commit()
        code, problems = release.build(self.repo, self.out)
        self.assertEqual(code, 1)
        self.assertTrue(problems[0].startswith("README.md:1:"))

    def test_private_name_in_a_path_refuses_the_tree(self):
        (self.repo / "docs").mkdir()
        (self.repo / "docs/secretcorp-setup.md").write_text("clean words\n")
        self.commit()
        code, problems = release.build(self.repo, self.out)
        self.assertEqual(code, 1)
        self.assertIn("docs/secretcorp-setup.md: path matches \\bsecretcorp\\b", problems)

    def test_exclude_entry_outside_the_tree_is_refused(self):
        sentinel = pathlib.Path(self.tmp.name, "x")
        sentinel.mkdir()
        (self.repo / ".release-exclude").write_text("../x\ntools/offlimits.txt\n")
        self.commit()
        code, problems = release.build(self.repo, self.out)
        self.assertEqual(code, 1)
        self.assertEqual(problems, ["../x: exclude entries must stay inside the tree"])
        self.assertTrue(sentinel.is_dir())

    def test_drop_never_deletes_outside_the_tree(self):
        sentinel = pathlib.Path(self.tmp.name, "x")
        sentinel.mkdir()
        self.out.mkdir()
        for rel in ("../x", str(sentinel), "a/../../x", "."):
            with self.assertRaises(ValueError):
                release.drop(self.out, [rel])
        self.assertTrue(sentinel.is_dir() and self.out.is_dir())

    def test_uncommitted_file_never_leaks(self):
        (self.repo / "stray.txt").write_text("not committed\n")
        self.assertEqual(release.build(self.repo, self.out)[0], 0)
        self.assertFalse((self.out / "stray.txt").exists())

    def test_no_patterns_refuses(self):
        (self.repo / "tools/offlimits.txt").write_text("# empty\n")
        self.commit()
        self.assertEqual(release.build(self.repo, self.out)[0], 1)

    @unittest.skipUnless(pathlib.Path(__file__).resolve().parent.parent.joinpath(".release-exclude").exists(),
                         "public tree: the deny list stays in the private repo")
    def test_this_repo_keeps_a_deny_list(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        self.assertIn("tools/offlimits.txt", release.read_lines(root / ".release-exclude"))
        self.assertTrue(release.read_lines(root / "tools" / "offlimits.txt"))


class ShipCheckSweep(unittest.TestCase):
    """The ship gate runs the release sweep, so a private word is caught at push, not at the dry run."""

    def tree(self, files):
        root = pathlib.Path(self.tmp.name, "snap")
        src = pathlib.Path(__file__).resolve().parent.parent
        files = {".ship-check": (src / ".ship-check").read_text(), "tools/release.py": (src / "tools/release.py").read_text(),
                 "tools/mutate.py": "", "tests/__init__.py": "", "tests/test_ok.py": "", **files}
        for rel, text in files.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return root

    def run_check(self, root):
        return subprocess.run(["bash", ".ship-check"], cwd=root, capture_output=True, text=True)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.private = {".release-exclude": "tools/offlimits.txt\n", "tools/offlimits.txt": "\\bsecretcorp\\b\n"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_ship_check_refuses_an_off_limits_word(self):
        r = self.run_check(self.tree({**self.private, "hooks/a.py": "# from secretcorp\n"}))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("hooks/a.py:1: \\bsecretcorp\\b", r.stderr)

    def test_ship_check_passes_a_clean_tree(self):
        r = self.run_check(self.tree({**self.private, "hooks/a.py": "x = 1\n"}))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_ship_check_skips_the_sweep_in_the_public_tree(self):
        r = self.run_check(self.tree({"hooks/a.py": "x = 1\n"}))
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
