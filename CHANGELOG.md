# Changelog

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
