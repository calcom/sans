# Google Fonts article images (dark mode)

Dark-mode versions of the animations shipped in calcom/sans
`documentation/images/svg/`, for the Cal Sans “About” article on Google Fonts.

**Cal Sans v2.020.** Every Cal Sans outline was regenerated from v2.020
(GEOM 25, opsz 10, wght 400, YTAS 720 for the UI cuts). VariableMorph and the
morphing letter in VariableMorph2 are drawn from Cal Anim Graph 6, a separate
animation font, and are unchanged.

**Spec:** MP4 (H.264, bt709, 30 fps except OpticalSize at 60, seamless loop), at most 1.4 MB,
at most 2048 × 1024 px.

**Full bleed:** the margin and rounded corners are cropped away. Each file is
the card itself.

**Please enclose these.** We’d like them shown in a rounded container, the way
the Google Sans article does
(<https://fonts.google.com/specimen/Google+Sans/about>). We removed our own
edges and corners so the page can supply them.

**Colors:**

| Role | Value | Note |
| --- | --- | --- |
| Card fill | `#1e1f20` | Google’s dark surface-container, one step up from the `#131314` article background, so the card reads as enclosed in dark mode too. |
| Foreground | `#ffffff` | |
| Raised marks (diamonds, slider thumbs, bubble text) | `#282a2c` | One step above the card, as white is one step above the light card. |
| Chips | `#333537` | GitHub’s bluish grays are replaced by neutral grays at the same step. |

StickerCode keeps its green card.

| File | Size (px) | Loop |
| --- | --- | --- |
| CalGraphics-top-dark.mp4 | 1916 × 1022 | 8 s |
| CalThreeWays-1-dark.mp4 (GEOM Variable Axis) | 1916 × 1022 | 2 s |
| CalThreeWays-2-dark.mp4 (Stylistic Sets & Character Variants) | 1916 × 1022 | 24 s |
| CalThreeWays-3-dark.mp4 (Fork with the Web App) | 1916 × 1022 | 16 s |
| Geometry-dark.mp4 | 1916 × 1022 | 3.3 s |
| Interoperable-dark.mp4 | 1916 × 1024 | 19.35 s |
| OpticalSize-dark.mp4 | 1916 × 1022 | 7 s (60 fps) |
| StickerCode-dark.mp4 | 1916 × 1022 | 9.44 s |
| VariableMorph-dark.mp4 | 2048 × 956 | 3 s |
| VariableMorph2-dark.mp4 | 2048 × 956 | 5 s |

These two don't move, so they ship as SVG, the way the Google Sans article serves its stills. Each has the same crop and colors as the videos, plus an opaque card rect. Embedded fonts are complete, never subset.

| File | Size |
| --- | --- |
| geometry-mach-5-dark.svg | 1428 × 1197 (outlines, no fonts) |
| GeomAxis-dark.svg | 1920 × 1650 (full Cal Sans VF v2.020 + Paper Mono embedded) |

CalLines and CalStatics are not here. Both are static and very tall (1520 × 3548
and 1520 × 4138), so neither fits within 2048 × 1024.
