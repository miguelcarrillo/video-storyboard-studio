import unittest

import build_storyboard as bs


class ParsingTests(unittest.TestCase):
    def test_parse_finite_float(self):
        self.assertEqual(bs.parse_finite_float(None), 0.0)
        self.assertEqual(bs.parse_finite_float("bad", 1.5), 1.5)
        self.assertEqual(bs.parse_finite_float("inf"), 0.0)
        self.assertEqual(bs.parse_finite_float("nan"), 0.0)
        self.assertEqual(bs.parse_finite_float("87"), 87.0)
        self.assertEqual(bs.parse_finite_float(92), 92.0)
        self.assertEqual(bs.parse_finite_float(True), 0.0)

    def test_extract_json_object(self):
        self.assertEqual(bs.extract_json_object('{"a": 1}'), {"a": 1})
        self.assertEqual(bs.extract_json_object('\ufeff```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(bs.extract_json_object('Here is the result: {"a": {"b": 2}} done'), {"a": {"b": 2}})
        with self.assertRaises(ValueError):
            bs.extract_json_object("[1, 2, 3]")
        with self.assertRaises(ValueError):
            bs.extract_json_object("no json here")

    def test_normalize_category(self):
        self.assertEqual(bs.normalize_category("concept"), "Concept")
        self.assertEqual(bs.normalize_category("  process/workflow "), "Process/Workflow")
        self.assertEqual(bs.normalize_category("Reference/Bibliography"), "Reference/Bibliography")
        self.assertEqual(bs.normalize_category("unknown"), "Concept")
        self.assertEqual(bs.normalize_category(None), "Concept")

    def test_validate_and_split_rich_moments(self):
        valid_frames = {"frame_0060_0095s.jpg", "frame_0001_0000s.jpg"}
        parsed = {
            "video_title": "Kubernetes",
            "overall_summary": "Summary",
            "moments": [
                {
                    "timestamp": "01:27-01:32",
                    "seconds": 87,
                    "category": "Instructions",
                    "title": "Declarative YAML Deployment Manifests",
                    "speech_summary": "A manifest declares desired state. The controller reconciles it. Changes are applied declaratively.",
                    "frame_file": "frames/frame_0060_0095s.jpg",
                    "selection_rationale": "Later frame shows complete manifest.",
                },
                {
                    "timestamp": "01:27",
                    "end_timestamp": "01:32",
                    "seconds": 87,
                    "category": "Process/Workflow",
                    "title": "Grouped with sections",
                    "speech_summary": ["Bullet one", "Bullet two"],
                    "sections": ["Bullet one", {"title": "Step", "text": "Bullet three"}],
                    "frame_file": "frame_0001_0000s.jpg",
                },
                {
                    "timestamp": "",
                    "end_seconds": 92,
                    "seconds": "87",
                    "category": "mystery",
                    "title": "",
                    "speech_summary": "Combined takeaway.",
                    "sub_points": ["Point A", {"text": "Point B"}],
                    "frame_file": "missing.jpg",
                },
                "not a dict",
            ],
            "trajectory": {
                "sources_used": "only one",
                "key_decisions": ["deduped"],
                "uncertainties": ["timing"],
            },
        }
        sb, traj = bs.validate_and_split(parsed, valid_frames, "fallback", "kubernetes.mp4", ["ignored.txt"])
        self.assertEqual(sb["video_title"], "Kubernetes")
        self.assertEqual(len(sb["moments"]), 3)

        m0 = sb["moments"][0]
        self.assertEqual(m0["timestamp"], "01:27–01:32")
        self.assertEqual(m0["frame_file"], "frame_0060_0095s.jpg")
        self.assertEqual(m0["category"], "Instructions")

        m1 = sb["moments"][1]
        self.assertEqual(m1["timestamp"], "01:27–01:32")
        self.assertEqual(m1["sub_points"], ["Bullet one", "Step: Bullet three"])
        self.assertEqual(m1["speech_summary"], "Bullet one Bullet two")

        m2 = sb["moments"][2]
        self.assertEqual(m2["timestamp"], "01:27–01:32")
        self.assertEqual(m2["seconds"], 87.0)
        self.assertEqual(m2["category"], "Concept")
        self.assertEqual(m2["title"], "Key Concept")
        self.assertEqual(m2["frame_file"], None)
        self.assertEqual(m2["sub_points"], ["Point A", "Point B"])

        self.assertEqual(traj["video_file"], "kubernetes.mp4")
        self.assertEqual(traj["sources_used"], ["only one"])
        self.assertEqual(traj["sources_ignored"], ["ignored.txt"])
        self.assertEqual(traj["key_decisions"], ["deduped"])
        self.assertEqual(traj["uncertainties"], ["timing"])
        self.assertEqual(len(traj["moment_rationales"]), 3)

    def test_validate_and_split_requires_moments(self):
        with self.assertRaises(ValueError):
            bs.validate_and_split({"video_title": "x"}, set(), "f", "v.mp4", [])
        with self.assertRaises(ValueError):
            bs.validate_and_split({"moments": "nope"}, set(), "f", "v.mp4", [])

    def test_validate_and_split_defaults_and_alternate_summary_key(self):
        parsed = {
            "moments": [
                {"seconds": 5, "summary": "Fallback summary", "frame_file": "f.jpg", "time_range": "00:05 - 00:10"},
            ]
        }
        sb, traj = bs.validate_and_split(parsed, {"f.jpg"}, "My Fallback", "v.mp4", [])
        self.assertEqual(sb["video_title"], "My Fallback")
        m = sb["moments"][0]
        self.assertEqual(m["speech_summary"], "Fallback summary")
        self.assertEqual(m["timestamp"], "00:05–00:10")
        self.assertEqual(m["frame_file"], "f.jpg")
        self.assertEqual(traj["sources_used"], ["transcript (v.mp4)", "candidate_frames"])
        self.assertEqual(traj["sources_ignored"], [])


if __name__ == "__main__":
    unittest.main()
