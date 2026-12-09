import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import mutate  # noqa: E402


class Mutate(unittest.TestCase):
    def test_the_readme_counts_the_mutations(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "README.md")) as f:
            self.assertIn(f"{len(mutate.MUTANTS)} of {len(mutate.MUTANTS)} mutations caught", f.read())

    def test_a_mutant_that_does_not_compile_is_broken_not_caught(self):
        ids = mutate.test_ids()
        row = ("syntax error", "hooks/undo_after.py", "def main():", "def main(:", "test_clean_push_allowed")
        self.assertEqual(mutate.run(row, ids)[0], "BROKEN")

    def test_a_mutant_that_compiles_still_runs_its_test(self):
        ids = mutate.test_ids()
        row = ("guard off", "hooks/guard_push.py", "    if push[\"mirror\"]:", "    if False:",
               "test_delete_mirror_and_head_forms")
        self.assertEqual(mutate.run(row, ids)[0], "CAUGHT")
