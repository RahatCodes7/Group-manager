# Bundled fonts

The leaderboard image (`chat_activity.generate_leaderboard_image`) draws user
display names with Pillow. Pillow needs real font files for anything beyond
ASCII; without them it falls back to a tiny Latin-only bitmap font and every
non-Latin name renders as boxes (tofu).

`python:3.11-slim` ships **no fonts at all**, so deployments used to render
Bangla/Devanagari/Arabic/CJK/emoji names as empty boxes — despite the README
claiming Unicode fallback.

## How fonts are found

`chat_activity._font_dirs()` searches, in order:

1. `$FONT_DIR` (explicit override)
2. this `fonts/` directory (bundled — works on a bare container)
3. `/app/fonts`
4. OS font directories (`/usr/share/fonts`, `~/.fonts`, …)

## What is bundled here

* `DejaVuSans.ttf` / `DejaVuSans-Bold.ttf` — Latin, Cyrillic, Greek.
  License: `LICENSE-DejaVu.txt` (Bitstream Vera / public-domain additions).

The Docker image additionally installs `fonts-noto-core` and
`fonts-noto-color-emoji`, which cover Bengali, Devanagari, Arabic, Hebrew,
Thai, CJK, Hangul and emoji. To extend coverage on non-Docker hosts, drop the
matching Noto `.ttf` files into this directory (they are picked up by the
filename patterns in `_FONT_FAMILY_PATTERNS`).
