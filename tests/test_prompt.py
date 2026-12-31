import json
import unittest
from pathlib import Path

import build_storyboard as bs


class PromptTests(unittest.TestCase):
    def _prompt(self, **kwargs):
        params = dict(
            base_instructions="BASE INSTRUCTIONS",
            video_name="video.mp4",
            frames_dir=Path("frames"),
            excluded_files=["ignored.txt"],
            transcript=[{"start": 0, "end": 5, "timestamp": "00:00", "text": "hello"}],
            frames=[{"file": "frame_0000_0000s.jpg", "seconds": 0.0}],
        )
        params.update(kwargs)
        return bs.build_agent_prompt(**params)

    def test_prompt_payload_and_defaults(self):
        prompt = self._prompt()
        self.assertIn("BASE INSTRUCTIONS", prompt)
        self.assertIn("OUTPUT LANGUAGE (English)", prompt)
        self.assertNotIn("TIME-WINDOW MODE", prompt)
        self.assertNotIn("PREVIOUS ATTEMPT ERROR", prompt)
        payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
        self.assertEqual(payload["video_file"], "video.mp4")
        self.assertEqual(payload["excluded_files_ignored"], ["ignored.txt"])
        self.assertEqual(payload["allowed_categories"], sorted(bs.ALLOWED_CATEGORIES))
        self.assertNotIn("time_window", payload)

    def test_spanish_language_rule(self):
        prompt = self._prompt(output_language="es")
        self.assertIn("OUTPUT LANGUAGE (Spanish / Español)", prompt)
        self.assertIn("Write every human-readable text field in Spanish", prompt)
        self.assertIn("Keep JSON keys and the allowed", prompt)
        self.assertIn("OUTPUT LANGUAGE (English)", self._prompt(output_language="invalid"))

    def test_window_rule_and_payload(self):
        window_info = {
            "chunk_index": 1,
            "total_chunks": 2,
            "start_sec": 0.0,
            "end_sec": 600.0,
            "window_label": "00:00 - 10:00",
        }
        prompt = self._prompt(window_info=window_info, output_language="es")
        self.assertIn("TIME-WINDOW MODE (00:00 - 10:00)", prompt)
        self.assertIn("inside [0.0s, 600.0s]", prompt)
        self.assertIn("OUTPUT LANGUAGE (Spanish / Español)", prompt)
        payload = json.loads(prompt.split("INPUT DATA:\n", 1)[1])
        self.assertEqual(payload["time_window"], window_info)

    def test_repair_block(self):
        prompt = self._prompt(repair_error="Missing moments")
        self.assertIn("PREVIOUS ATTEMPT ERROR: Missing moments", prompt)
        self.assertIn("Return ONLY a single valid JSON object", prompt)

    def test_production_prompt_has_grouping_rules(self):
        text = Path("prompts/agent_final.md").read_text(encoding="utf-8")
        self.assertIn("largely unchanged primary visual/diagram", text)
        self.assertIn("merge them into one card", text)
        self.assertIn("sub_points", text)
        self.assertIn("seconds = primary/start timestamp", text)
        self.assertIn("COMPLETENESS & CARD DETAIL", text)
        self.assertIn("2-4 short bullet strings", text)
        self.assertIn("Typical 10-minute explanatory videos", text)


if __name__ == "__main__":
    unittest.main()
