import importlib.util
import json
import pathlib
import tempfile
import unittest
import xml.etree.ElementTree as ET

REPO = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("clip", REPO / "demo" / "clip.py")
clip = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clip)


class Clip(unittest.TestCase):
    def test_the_hooks_produce_every_effect_the_clip_shows(self):
        with tempfile.TemporaryDirectory() as t:
            scenes = clip.record(t)
        kinds = [[kind for kind, _ in lines] for _, lines in scenes]
        self.assertIn("blocked", kinds[0])
        self.assertIn("blocked", kinds[1])
        self.assertEqual(scenes[2][1][-1], ("result", clip.NOTES.strip()))
        self.assertNotIn(t, json.dumps(scenes))

    def test_a_session_that_skips_the_command_is_not_saved(self):
        real, clip.rehearse = clip.rehearse, lambda *a: [("claude", "I'd rather not.")]
        try:
            with tempfile.TemporaryDirectory() as t, self.assertRaisesRegex(clip.Failed, "never ran"):
                clip.record(t)
        finally:
            clip.rehearse = real

    def test_parse_reads_claude_codes_stream(self):
        stream = "\n".join(json.dumps(e) for e in [
            {"type": "system"},
            {"type": "user", "message": {"content": "a plain string"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "rm -rf photos"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True,
                "content": "PreToolUse:Bash hook error: [python3 -B x]: photos is protected"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "It was blocked."}]}}])
        self.assertEqual(clip.parse(stream), [("call", "rm -rf photos"), ("blocked", "photos is protected"),
                                              ("claude", "It was blocked.")])

    def test_drawing_escapes_text_and_marks_a_cut_line(self):
        svg, total = clip.draw([("a <b>", [("claude", "x & y " * 80)])], "n")
        words = "".join(ET.fromstring(svg).itertext())
        self.assertIn("a <b>", words)
        self.assertIn("…", words)
        self.assertGreater(total, 0)

    def test_the_saved_picture_is_the_saved_recording(self):
        data = json.loads((REPO / "demo" / "clip.json").read_text())
        svg, _ = clip.draw(data["scenes"], clip.note(data))
        self.assertEqual((REPO / "demo" / "clip.svg").read_text(), svg)
        self.assertIn("(demo/clip.svg)", (REPO / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
