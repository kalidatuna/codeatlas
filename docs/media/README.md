# CodeAtlas media kit

Everything here is free to use in videos, posts and articles about CodeAtlas. All recordings and screenshots are real output of CodeAtlas 0.6.0, not mock-ups.

Base URL for direct downloads: `https://kutyfuty.github.io/codeatlas/media/<file>`
(or `https://raw.githubusercontent.com/kutyfuty/codeatlas/main/docs/media/<file>`)

## Screen recordings (silent, H.264 MP4)

| File | Size | What happens |
|---|---|---|
| `codeatlas-demo-vertical-1080x1920.mp4` | 21 s, 9:16 | Presentation mode on Flask's code: zoom into `render_template`, trace its blast radius (40 callers turn red, "Risk: CRITICAL"), zoom out, repeat for `url_for`. Best for TikTok / Reels / Shorts. |
| `codeatlas-demo-vertical-full-ui-1080x1920.mp4` | 26 s, 9:16 | Full UI on a phone-sized screen: hubs list, blast radius, cycles tab, folders view, search. |
| `codeatlas-demo-16x9-1920x1080.mp4` | 21 s, 16:9 | Same as the first one, landscape. |
| `codeatlas-demo-16x9-full-ui-1920x1080.mp4` | 24 s, 16:9 | Full desktop UI tour. |

## Stills

| File | Use |
|---|---|
| `before-after-tr-1080x1920.png` / `before-after-en-1080x1920.png` | Hook frame: "1,220 warnings (old version) → 3 really dead (new version)" on a 146,000-line game site. |
| `terminal-scan-mezarcafe-*.png` | `codeatlas scan` on Mezar Café: 457 files, 5,402 call edges, hubs and cycles. |
| `terminal-ci-new-cycle-*.png` | `codeatlas check --baseline` failing a PR that adds a circular dependency. |
| `xray-<project>-story.png` (1080×1920) and `xray-<project>-card.png` (1200×630) | "Architecture X-ray" cards for Mezar Café, MezarBot, Twinely and Flask, made with `codeatlas export --format story/card`. |

More: [`../screenshot-blast-radius.jpg`](../screenshot-blast-radius.jpg), [`../screenshot-overview.jpg`](../screenshot-overview.jpg), [`../card-flask.png`](../card-flask.png), live demo at https://kutyfuty.github.io/codeatlas/demo/flask/ (add `?present` for the full-screen presentation mode).

## Facts you can quote

- Zero runtime dependencies: pure Python standard library. `pip install codeatlas-viz` or `uvx codeatlas-viz serve .`
- Languages: Python, JavaScript, TypeScript, Svelte, Go, Rust, Java, C, C++.
- Mezar Café (multiplayer browser game site, 220+ registered players): 457 files, 146,299 lines scanned in 4 seconds on a 2-core ARM cloud VM; 3 functions nothing calls; 5 call cycles.
- Version 0.4.1 reported 1,220 "unreferenced" functions on the same project; framework-aware analysis in 0.6.0 brings it to 3 (checked by hand).
- MCP server with 11 tools; `check_changes` lets Claude Code verify its own edits (new cycles, layer-rule violations, risk level) before finishing.
- MIT licensed, made by one developer.

## Video script (30–40 s, vertical)

See [VIDEO_BRIEF.md](VIDEO_BRIEF.md) for a Turkish and English script, shot list and ready-to-use prompts for AI video tools.
