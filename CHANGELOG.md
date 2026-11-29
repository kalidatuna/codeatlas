# Changelog

## 0.6.0 (2026-11-29)

**New**
- Change risk level (LOW / MEDIUM / HIGH / CRITICAL) with plain-language reasons in `impact`, PR comments, MCP `check_changes`/`blast_radius` and the UI.
- `codeatlas init`: writes `.codeatlas.toml` with today's baseline and boundary rules suggested from your folder layout.
- `codeatlas export --format card` (1200×630) and `--format story` (1080×1920): shareable "architecture X-ray" images.
- Presentation mode (`?present`): full-screen graph with a floating detail card for demos and screen recordings.
- Media kit in `docs/media/` (vertical and 16:9 screen recordings, screenshots, cards, video script).

**Accuracy: framework-aware dead code**
- Public methods of classes extending external frameworks (discord.py, Django, unittest, React, BaseHTTPRequestHandler), module-level `setup`/`main`/`handler`, imports and package re-exports, names used as strings (`getattr`, serde defaults, handler maps).
- Rust: `impl Trait for` methods, `#[...]`-attributed functions, handlers passed by path (`post(auth::register)`); Java annotations; C/C++/Go/Java entrypoints.
- JS/TS/Svelte: exports, function expressions, markup handlers (`onclick={save}`), calls inside template literals (`${badge(x)}`).
- Self-declared generated files (`@generated`, `DO NOT EDIT`) are skipped.
- On four real projects the unreferenced list went from hundreds of false alarms to a handful of genuinely unused functions.

## 0.5.0 (2026-11-29)

**New**
- `codeatlas export --format site`: publish the interactive call graph as a static site (GitHub Pages, any host). Blast radius runs in the browser; code previews link to GitHub (`--source-url`) or are embedded (`--embed-source`). [Live demo](https://kutyfuty.github.io/codeatlas/).
- `codeatlas export --format badge`: SVG architecture health badge for your README.
- MCP `check_changes`: lets a coding agent verify its edits (new cycles, new boundary-rule violations, health delta, blast radius) against a git ref.
- MCP `get_symbol` (source + callers + callees in one call) and `get_file_outline`.
- The MCP graph refreshes automatically when scanned files change.
- `uvx codeatlas-viz <command>` works directly; `codeatlas mcp` defaults to `$CLAUDE_PROJECT_DIR`.
- Claude Code plugin: `/plugin marketplace add kutyfuty/codeatlas`.
- UI works on phones; blast radius focuses the view on affected nodes.
- C, C++ and Java: `main()` and methods named like Go/Rust keywords (`go`, `select`, `match`...) are detected.

**Accuracy**
- Untyped and chained member calls only bind to explicitly imported modules and never to generic names (`client.get()` no longer resolves to an unrelated `get` method); package re-exports (`flask.make_response`) resolve.

## 0.4.2 (2026-11-29)

**Security**
- Git option injection: refs starting with `-` (e.g. `--output=FILE`) could truncate files via `/api/impact`, the MCP `blast_radius` tool or CLI flags. Now rejected everywhere.
- `codeatlas serve` no longer exposes local files to other websites: no wildcard CORS, Host-header and `Sec-Fetch-Site` checks, previews limited to scanned source files.

**Accuracy**
- Kind-aware call resolution (bare calls never hit methods, member calls never hit plain functions), module-qualified calls, nested-helper preference.
- Reference-aware dead code (`ref_count`): callbacks, bound methods, decorators, dunder/test hooks, module-level calls and overrides count as references.
- JS regex literals no longer break brace matching; nested function calls are attributed correctly.
- Cycles are no longer capped at 25; duplicate `@property`/setter IDs are merged.
