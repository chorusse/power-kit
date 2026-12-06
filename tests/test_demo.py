import json
import pathlib
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent


class Demo(unittest.TestCase):
    def test_readme_dates_the_recording(self):
        meta = json.loads((REPO / "demo" / "prove.meta").read_text())
        line = f"Recorded {meta['date']} with Claude Code {meta['claude']}"
        self.assertIn(line, (REPO / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
