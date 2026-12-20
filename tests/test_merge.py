import unittest

import build_storyboard as bs


def mk(sec, title, ff, extra=None, rationale="r"):
    moment = {
        "timestamp": bs.format_mmss(sec),
        "seconds": sec,
        "category": "Concept",
        "title": title,
        "speech_summary": f"sum {title}",
        "sub_points": [],
        "transcript_excerpt": "",
        "frame_file": ff,
        "selection_rationale": rationale,
    }
    if extra:
        moment.update(extra)
    return moment


class MergeTests(unittest.TestCase):
    def test_truncate_summary(self):
        text = "one two three four five six seven eight nine ten"
        truncated = bs._truncate_summary(text, 20)
        self.assertLessEqual(len(truncated), 20)
        self.assertTrue(truncated.endswith("…"))
        self.assertEqual(bs._truncate_summary("short", 20), "short")

    def test_merge_dedupes_boundary_and_preserves_chunk_summaries(self):
        sb1 = {
            "video_title": "Title A",
            "overall_summary": "First part.",
            "moments": [mk(590, "YAML Deployment Manifests", "a.jpg"), mk(100, "Intro Concept", None)],
        }
        tr1 = {"key_decisions": ["kd1"], "uncertainties": ["u1"]}
        sb2 = {
            "video_title": "Title B",
            "overall_summary": "Second part.",
            "moments": [
                mk(592, "YAML deployment manifests for apps", "b.jpg"),
                mk(597, "Other", "a.jpg"),
                mk(700, "New Topic", "c.jpg", {"sub_points": ["x"]}),
            ],
        }
        tr2 = {"key_decisions": ["kd1"], "uncertainties": ["u2"]}
        merged, mtraj = bs.merge_chunk_results(
            [("chunk_01", sb1, tr1), ("chunk_02", sb2, tr2)], "fallback", "v.mp4", ["e.txt"]
        )
        self.assertEqual(merged["video_title"], "Title A")
        self.assertEqual(merged["overall_summary"], "First part. Second part.")
        self.assertEqual(
            merged["chunk_summaries"],
            [{"chunk": "chunk_01", "summary": "First part."}, {"chunk": "chunk_02", "summary": "Second part."}],
        )
        self.assertEqual([m["seconds"] for m in merged["moments"]], [100.0, 590.0, 700.0])
        self.assertEqual(merged["moments"][1]["frame_file"], "a.jpg")
        self.assertEqual(merged["moments"][2]["sub_points"], ["x"])
        self.assertNotIn("_chunk", merged["moments"][0])
        self.assertEqual(mtraj["sources_used"][-1], "time_windows (2 chunks)")
        self.assertIn("Deduplicated 2 overlapping boundary moment(s) across time windows.", mtraj["key_decisions"])
        self.assertIn("[chunk_01] kd1", mtraj["key_decisions"])
        self.assertIn("[chunk_02] kd1", mtraj["key_decisions"])
        self.assertEqual(mtraj["uncertainties"], ["[chunk_01] u1", "[chunk_02] u2"])
        self.assertEqual(len(mtraj["moment_rationales"]), 3)
        self.assertEqual(mtraj["sources_ignored"], ["e.txt"])

    def test_merge_fills_missing_frame_from_duplicate(self):
        sb1 = {"video_title": "T", "overall_summary": "", "moments": [mk(590, "YAML Deployment Manifests", None, rationale="r1")]}
        sb2 = {"video_title": "T", "overall_summary": "", "moments": [mk(592, "YAML deployment manifests", "b.jpg", rationale="r2")]}
        merged, traj = bs.merge_chunk_results([("c1", sb1, {}), ("c2", sb2, {})], "T", "v.mp4", [])
        self.assertEqual(len(merged["moments"]), 1)
        self.assertEqual(merged["moments"][0]["frame_file"], "b.jpg")
        self.assertEqual(traj["sources_ignored"], [])
        self.assertEqual(merged["chunk_summaries"], [])

    def test_merge_single_chunk_summary_not_truncated_or_labelled(self):
        sb = {"video_title": "Single", "overall_summary": "A" * 1000, "moments": []}
        merged, traj = bs.merge_chunk_results([("chunk_01", sb, {})], "fallback", "v.mp4", [])
        self.assertEqual(merged["overall_summary"], "A" * 1000)
        self.assertEqual(merged["video_title"], "Single")
        self.assertFalse(any("overall_summary capped" in d for d in traj["key_decisions"]))

    def test_merge_caps_multi_chunk_overall_summary_but_keeps_details(self):
        sb1 = {"video_title": "Long", "overall_summary": "First " * 80, "moments": []}
        sb2 = {"video_title": "Long", "overall_summary": "Second " * 80, "moments": []}
        merged, traj = bs.merge_chunk_results([("c1", sb1, {}), ("c2", sb2, {})], "long", "v.mp4", [])
        self.assertLessEqual(len(merged["overall_summary"]), bs.MAX_OVERALL_SUMMARY_CHARS)
        self.assertTrue(merged["overall_summary"].endswith("…"))
        self.assertEqual(len(merged["chunk_summaries"]), 2)
        self.assertEqual(merged["chunk_summaries"][0]["summary"], ("First " * 80).strip())
        self.assertTrue(any("overall_summary capped" in d for d in traj["key_decisions"]))


if __name__ == "__main__":
    unittest.main()
