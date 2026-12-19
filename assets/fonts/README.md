# Bundled Offline Fonts

These fonts are copied locally for deterministic, zero-CDN Chromium/Playwright rendering across English (`en`), Hindi (`hi`), and Marathi (`mr`).

| File | Family | License |
| --- | --- | --- |
| `Inter-Regular.ttf` | Inter | SIL Open Font License 1.1 (OFL-1.1) |
| `Inter-Bold.ttf` | Inter | SIL Open Font License 1.1 (OFL-1.1) |
| `NotoSansDevanagari-Regular.ttf` | Noto Sans Devanagari | SIL Open Font License 1.1 (OFL-1.1) |
| `NotoSansDevanagari-Bold.ttf` | Noto Sans Devanagari | SIL Open Font License 1.1 (OFL-1.1) |

Source: copied from sibling workspace `Social Media Management/frontend/src/assets/fonts/`.
Note: Both Regular/Bold pairs share identical byte sizes (variable font files bundled under static weight filenames); `@font-face` rules declare explicit `font-weight: 400` and `700` mappings so CSS font selection stays deterministic.
