import unittest

import build_storyboard as bs


def sample_storyboard():
    return {
        "video_title": "Demo <Title>",
        "overall_summary": "HUGE DESCRIPTION THAT SHOULD NOT BE RENDERED " * 20,
        "moments": [
            {
                "timestamp": "01:27–01:32",
                "seconds": 87.0,
                "category": "Instructions",
                "title": "Declarative YAML Deployment Manifests",
                "speech_summary": "Combined takeaway.",
                "sub_points": ["Point A", "Point B"],
                "frame_file": "frame_0060_0095s.jpg",
                "selection_rationale": "r",
            },
            {
                "timestamp": "02:00",
                "seconds": 120.0,
                "category": "Pitfall",
                "title": "No frame case",
                "speech_summary": "Short.",
                "sub_points": [],
                "frame_file": None,
            },
            {
                "timestamp": "02:30",
                "seconds": 150.0,
                "category": "Concept",
                "title": "Bullet summary case",
                "speech_summary": "Bullet summary case. Bullet one. Bullet two.",
                "sub_points": ["Bullet summary case. Bullet one. Bullet two."],
                "frame_file": "frame_0001_0000s.jpg",
            },
        ],
    }


class RenderTests(unittest.TestCase):
    def test_english_render_structure_and_features(self):
        out = bs.render_storyboard_html(sample_storyboard(), "../work/demo/frames", "en")
        # 1) Overview/description block is not rendered.
        self.assertNotIn("HUGE DESCRIPTION", out)
        self.assertNotIn('class="lead"', out)
        # 2) Title first, metadata row below it.
        self.assertLess(out.index('<h2 class="card-title">'), out.index('<div class="meta">'))
        self.assertIn('<span class="badge">Instructions</span>', out)
        self.assertIn('<span class="ts">01:27–01:32</span>', out)
        self.assertIn('<span class="idx">#1 / 3</span>', out)
        self.assertIn('<span class="badge">Pitfall</span>', out)
        # 3) Collapsible images.
        self.assertIn('id="toggle-media"', out)
        self.assertIn('data-hide-label="Hide images"', out)
        self.assertIn('data-show-label="Show images"', out)
        self.assertIn("body.hide-media .media-col { display: none; }", out)
        self.assertIn('document.body.classList.toggle("hide-media")', out)
        self.assertIn("btn.textContent = hidden ? showLabel : hideLabel;", out)
        # 4) Design system tokens and embedded font.
        for token in ["#62d26f", "#f5f5f5", "#dbdbdb", "#e8834d", "JetBrains Mono", "@media print"]:
            self.assertIn(token, out)
        self.assertIn("data:font/woff2;base64,", out)
        # Accessibility / overflow safeguards.
        self.assertIn("overflow-wrap: anywhere;", out)
        self.assertIn("prefers-reduced-motion", out)
        # Media and fallbacks.
        self.assertIn('<img src="../work/demo/frames/frame_0060_0095s.jpg"', out)
        self.assertIn('<div class="cap">frame_0060_0095s.jpg</div>', out)
        self.assertIn('<div class="empty">No distinct frame selected</div>', out)
        self.assertIn('<ul class="sub-points"><li>Point A</li><li>Point B</li></ul>', out)
        # Escaping.
        self.assertIn("Demo &lt;Title&gt;", out)
        self.assertNotIn("Demo <Title>", out)
        # Language / labels.
        self.assertIn('<html lang="en">', out)
        self.assertIn("Print / Save PDF", out)

    def test_bullet_summary_not_duplicated(self):
        out = bs.render_storyboard_html(sample_storyboard(), "frames", "en")
        self.assertEqual(out.count("Bullet one"), 1)

    def test_spanish_render_localizes_ui_and_categories(self):
        out = bs.render_storyboard_html(sample_storyboard(), "frames", "es")
        self.assertIn('<html lang="es">', out)
        self.assertIn('<span class="badge">Instrucciones</span>', out)
        self.assertIn('<span class="badge">Error común</span>', out)
        self.assertIn('<span class="badge">Concepto</span>', out)
        self.assertIn("Imprimir / Guardar PDF", out)
        self.assertIn("Ocultar imágenes", out)
        self.assertIn("Mostrar imágenes", out)
        self.assertIn("No se seleccionó una imagen distinta", out)
        self.assertNotIn("HUGE DESCRIPTION", out)

    def test_invalid_language_falls_back_to_english(self):
        self.assertEqual(
            bs.render_storyboard_html(sample_storyboard(), "frames", "fr"),
            bs.render_storyboard_html(sample_storyboard(), "frames", "en"),
        )

    def test_legacy_storyboard_without_new_fields(self):
        legacy = {
            "video_title": "Title",
            "overall_summary": "Summary text",
            "moments": [
                {
                    "timestamp": "00:01",
                    "category": "Concept",
                    "title": "X",
                    "speech_summary": "Y",
                    "frame_file": None,
                }
            ],
        }
        out = bs.render_storyboard_html(legacy, "frames")
        self.assertIn('<p class="summary">Y</p>', out)
        self.assertNotIn('<ul class="sub-points">', out)
        self.assertNotIn("Summary text", out)

    def test_trajectory_markdown(self):
        sb, traj = bs.validate_and_split(
            {
                "video_title": "T",
                "overall_summary": "S",
                "moments": [
                    {
                        "timestamp": "00:10",
                        "seconds": 10,
                        "category": "Concept",
                        "title": "Thing",
                        "speech_summary": "Sum.",
                        "frame_file": None,
                        "selection_rationale": "Because.",
                    }
                ],
                "trajectory": {"key_decisions": ["d"], "uncertainties": ["u"]},
            },
            set(),
            "fallback",
            "v.mp4",
            ["ignored.txt"],
        )
        md = bs.render_trajectory_md(sb["video_title"], traj)
        self.assertIn("# Trajectory Log — T", md)
        self.assertIn("- ignored.txt", md)
        self.assertIn("- d", md)
        self.assertIn("- u", md)
        self.assertIn("Thing", md)
        self.assertIn("Because.", md)


if __name__ == "__main__":
    unittest.main()
