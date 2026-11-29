# Changelog

## 0.9.2 (2026-11-29)

Thanks to @tondad80-dev for both changes (#14, #15).
- `codeatlas init` now respects `[scan].ignore` and `--ignore`, and writes the effective patterns into the generated `.codeatlas.toml`, so the baseline and later `check` runs count the same files. `init --force` can replace an invalid config.
- Python 3.10 config fallback: strings follow TOML 1.0 escape rules; unsupported escapes, control characters and invalid Unicode scalars are reported as config errors instead of being accepted silently.

## 0.9.1 (2026-11-29)

- Resizable side panels: drag the edge between a panel and the graph; double-click it to reset. Widths are remembered in your browser.
- Pan with the right or middle mouse button, or Ctrl/Cmd + left drag, even when the press starts on a node; the browser context menu no longer opens over the graph and the selection is kept.

## 0.9.0 (2026-11-29)

Features users ask for most in other code-graph tools, rebuilt the zero-dependency way:
- **Test selection**: `codeatlas impact --format pytest` prints the pytest node IDs your change reaches (`pytest $(codeatlas impact --diff origin/main --format pytest)`); MCP `check_changes` and `blast_radius` include them.
- **Chokepoints**: betweenness centrality (Brandes) in `scan` and MCP `get_overview`.
- **Complexity**: McCabe cyclomatic complexity for Python functions, shown in the UI, `scan`, MCP and the risk score.
- **Test gaps**: heavily used functions no test reaches.
- **Parse cache**: unchanged files are not re-parsed on rescans (Django: 15 s → 2 s), so MCP auto-refresh and `serve` rescans are fast.
- **`codeatlas setup`**: registers the MCP server for Claude Code (`.mcp.json`), Cursor and VS Code, merging with existing configs.
- **Bounded MCP replies**: `blast_radius`, `get_callers`, `get_callees` cut long lists with exact totals and a `limit` argument (a Django hub: 1.7 MB → 27 KB).
- **Exports**: DOT (Graphviz) and GraphML (Gephi, yEd, Cytoscape).

## 0.8.0 (2026-11-29)

**Accuracy, measured** (new [`bench/`](bench/): recall against runtime calls from each project's test suite, precision against Jedi)
- Flask: recall 67.7% → **87.9%**, precision 88.9% → **99.5%**. Click (not used while tuning): recall 65.0% → **90.5%**, precision 98.4% → **99.2%**.
- `super().method()` resolves to the base class; `self.attr.method()` uses attribute types from constructors, annotations and annotated parameters (also inherited from base classes in the same file).
- Return annotations type locals and chained calls (`s = self.get_serializer()`, `self.make().dumps()`); calls on library types add no false edges.
- Calling a parameter or local variable (`load(f)`) no longer links to a same-named function.
- Virtual dispatch: `self.m()` and calls on untyped receivers also reach overrides in project subclasses; such edges are excluded from cycle detection so template-method patterns are not reported as cycles.
- Untyped receivers resolve to the only project method with that name (ignoring test fakes) or to the root of a single class family.
- pytest fixtures: `def test_x(runner)` uses the type the `runner` fixture returns.
- Decorators and default arguments are attributed to the enclosing scope where they run.
- `pkg.sub.func()` resolves to the submodule function; objects imported with lowercase names (`current_app`) fall back to method resolution.
- One pre-pass per file instead of several tree walks (Django: 11 s).

## 0.7.2 (2026-11-29)

**Phones and tablets** (checked on iPhone SE, iPhone 13, Pixel 7, Galaxy S9+, iPad Mini)
- Pinch-to-zoom and two-finger pan on the graph; on-screen zoom in / out / fit buttons on every device.
- Compact header: one row with view switch, search and a "More" menu for the other options (header height 203 → 121 px on an iPhone 13).
- Selecting a node opens the details as a bottom sheet with a close button; the focus graph is fitted into the visible area above it.
- Every tap target is at least 32 px (was 107 smaller ones); node hit areas stay finger-sized at any zoom level.

## 0.7.1 (2026-11-29)

- New: `--ignore PATTERN` (repeatable) on `scan`, `serve`, `export`, `impact`, `check`, `diff` and `mcp`, plus `[scan] ignore = [...]` in `.codeatlas.toml`. Patterns also apply to git baselines and to rescans in `serve` and `mcp`. Thanks @tondad80-dev for the first community contribution (#13)!

## 0.7.0 (2026-11-29)

**Usability on large codebases** (measured on Django: 3,004 files, 44k symbols, 58k edges)
- Large repos open on a folder overview (folders merged to two levels) with tests hidden; folder edges are weighted by call volume.
- Focus mode lays out the selected function's callers (left) and callees (right) in columns, two hops deep; it turns on automatically when you pick a function in a large graph.
- "Hide tests" toggle: hubs and fan-in/out reflect production code; the dead-code list still counts calls from tests.
- Blast radius draws the 80 closest callers, lists the rest and summarises "where it lands" by folder; switching views clears stale highlights.
- Labels show for important nodes and appear as you zoom in.
- "Start here" panel: busiest function, its blast radius, first cycle, unreferenced list.
- Clicks respond in ~0.1–0.4 s instead of 0.8–2 s (nodes are ranked once per view instead of re-sorted per click).
- Static sites store edges by index: Django's graph.json 26 MB → 15 MB (1.4 MB gzipped).

**Linux, macOS and Windows**
- CLI output never crashes on legacy Windows consoles (cp1252): redirected output is UTF-8, consoles replace characters they cannot show. Previously `export --format markdown` failed on `↔`.
- Tests for CRLF sources, symlinked project roots (macOS `/tmp`) and Windows-style paths; PyPI classifiers list all three OSes and Python 3.10–3.14.

**Safety and robustness**
- `export --format site` refuses to write into a non-empty folder it did not create (protects e.g. an existing `assets/`).
- CLI shows a scanning notice with file count and duration on interactive terminals.
- The MCP server answers `initialize` immediately and scans on the first tool call (no client start-up timeouts on big repos).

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
