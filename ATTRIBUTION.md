# Attribution & Third-Party Notices

This project builds on or references the following external work. All rights remain with the original creators; references here are for credit and provenance and do not imply endorsement.

## Demo / validation video

- **GraphQL Explained in 100 Seconds** — Fireship
  https://www.youtube.com/watch?v=eIQh02xuVw4

  Used as an early end-to-end test video during development, prompt evaluation, and grading. The screenshots in `docs/screenshots/` are generated from a synthetic demo storyboard created for this repository, not from frames of this video.

## Design system

- **System Design** — https://designed-to-scale.vercel.app/#/latency-throughput/1

  The `system-design/` directory contains a design-token / brand kit derived (reverse-engineered) from the linked site. The generated storyboard HTML applies its palette, typography, spacing, and layout conventions (white canvas, `#f5f5f5` surfaces, `#62d26f` accent, `#e8834d` secondary accent, JetBrains Mono, 8px radius).

  The MIT license in this repository covers the original pipeline code, prompts, tests, and documentation — not third-party brand assets or the original site's design. All rights in the original design and brand assets remain with their creators; review the original site's terms before redistributing the `system-design/` assets.

## Fonts

- **JetBrains Mono** — SIL Open Font License 1.1 — https://www.jetbrains.com/lp/mono/

## Runtime dependencies

- **faster-whisper** — MIT License
- **ImageHash** — BSD 2-Clause License
- **Pillow** — HPND License
- **ffmpeg** — LGPL/GPL (depending on build) — https://ffmpeg.org/legal.html
- **OpenCode** — https://opencode.ai/
