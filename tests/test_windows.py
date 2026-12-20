import unittest

import build_storyboard as bs


class TimeWindowTests(unittest.TestCase):
    def test_format_mmss(self):
        self.assertEqual(bs.format_mmss(0), "00:00")
        self.assertEqual(bs.format_mmss(87.4), "01:27")
        self.assertEqual(bs.format_mmss(3661), "01:01:01")
        self.assertEqual(bs.format_mmss(-5), "00:00")

    def test_estimate_duration(self):
        self.assertEqual(bs.estimate_duration([], []), 0.0)
        self.assertEqual(bs.estimate_duration([{"start": 1, "end": 42.5}], [{"seconds": 30}]), 42.5)
        self.assertEqual(bs.estimate_duration([], [{"seconds": 17}]), 17.0)
        # Invalid values do not crash.
        self.assertEqual(bs.estimate_duration([{"start": "bad", "end": None}], [{"seconds": "nope"}]), 0.0)

    def test_build_time_windows(self):
        self.assertEqual(bs.build_time_windows(0, 600, 20), [(0.0, float("inf"))])
        self.assertEqual(bs.build_time_windows(1500, 600, 20), [(0.0, 600.0), (580.0, 1180.0), (1160.0, 1500.0)])
        self.assertEqual(bs.build_time_windows(100, 600, 20), [(0.0, 100.0)])
        self.assertEqual(bs.build_time_windows(600, 600, 20), [(0.0, 600.0)])
        with self.assertRaises(ValueError):
            bs.build_time_windows(1000, 600, 600)
        with self.assertRaises(ValueError):
            bs.build_time_windows(1000, 100, 200)

    def test_slice_for_window_boundaries_and_pad(self):
        transcript = [
            {"start": 0, "end": 5, "text": "a"},
            {"start": 595, "end": 605, "text": "b"},
            {"start": 610, "end": 620, "text": "c"},
            {"start": 1190, "end": 1200, "text": "d"},
        ]
        frames = [{"file": f"f{i}.jpg", "seconds": s} for i, s in enumerate([0, 599, 604, 606, 1199, 1205])]
        wt, wf = bs.slice_for_window(transcript, frames, 0.0, 600.0)
        self.assertEqual([s["text"] for s in wt], ["a", "b"])
        self.assertEqual([f["seconds"] for f in wf], [0, 599, 604])
        wt, wf = bs.slice_for_window(transcript, frames, 1160.0, 1500.0)
        self.assertEqual([s["text"] for s in wt], ["d"])
        self.assertEqual([f["seconds"] for f in wf], [1199, 1205])

    def test_chunk_fingerprint_changes_with_inputs(self):
        base_kwargs = dict(
            base_instructions="PROMPT",
            output_language="en",
            model=None,
            win_start=0.0,
            win_end=600.0,
            win_transcript=[{"start": 0, "end": 5, "text": "hello"}],
            win_frames=[{"file": "f.jpg", "seconds": 1.0}],
        )
        baseline = bs.chunk_fingerprint(**base_kwargs)
        self.assertEqual(baseline, bs.chunk_fingerprint(**base_kwargs))
        changes = [
            {"base_instructions": "PROMPT v2"},
            {"output_language": "es"},
            {"model": "other/model"},
            {"win_start": 1.0},
            {"win_end": 601.0},
            {"win_transcript": [{"start": 0, "end": 5, "text": "bye"}]},
            {"win_frames": [{"file": "g.jpg", "seconds": 1.0}]},
        ]
        for change in changes:
            kwargs = dict(base_kwargs)
            kwargs.update(change)
            self.assertNotEqual(baseline, bs.chunk_fingerprint(**kwargs), change)


if __name__ == "__main__":
    unittest.main()
