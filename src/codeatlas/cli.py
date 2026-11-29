"""Command-line interface for CodeAtlas."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from .analysis import (
    AtlasConfig,
    _strip_dot_slash,
    compare_graphs,
    compute_impact,
    dump_json,
    evaluate_baseline_check,
    evaluate_check,
    format_check_text,
    format_diff_markdown,
    format_diff_text,
    format_impact_markdown,
    format_impact_text,
    load_config,
    bridge_symbols,
    load_graph_from_json,
    parse_rule_spec,
    pytest_node_ids,
    untested_hotspots,
    scan_git_ref,
    validate_git_ref,
)
from .mcp_server import serve_mcp_stdio
from .scanner import scan_directory
from .server import serve_graph
from .init_config import render_config, suggest_rules, write_config
from .site import export_site, render_badge, render_card


def _scan(root: Path, extra_ignores: list[str] | None = None):
    """scan_directory with a short notice on interactive terminals (big repos take seconds)."""
    import time

    interactive = sys.stderr.isatty()
    if interactive:
        print(f"Scanning {root} ...", end="", file=sys.stderr, flush=True)
    started = time.perf_counter()
    graph = scan_directory(root, extra_ignores=extra_ignores)
    if interactive:
        print(
            f"\r{len(graph.files)} files, {len(graph.nodes)} symbols in {time.perf_counter() - started:.1f}s"
            + " " * 10,
            file=sys.stderr,
            flush=True,
        )
    return graph


def _print_summary(root: Path, extra_ignores: list[str]) -> int:
    graph = _scan(root, extra_ignores)
    stats = graph.stats()

    print(f"CodeAtlas v{__version__} — {graph.root}")
    print("-" * 60)
    print(
        f"Files: {stats['total_files']}  |  "
        f"Symbols: {stats['total_symbols']}  |  "
        f"Call Edges: {stats['total_edges']}  |  "
        f"Cycles: {stats['cycle_count']}  |  "
        f"Health: {stats['health_score']}/100"
    )
    if stats["languages"]:
        langs = ", ".join(f"{k}: {v}" for k, v in sorted(stats["languages"].items()))
        print(f"Languages: {langs}")

    if stats["hotspots"]:
        print("\nTop Call-Graph Hubs:")
        for hub in stats["hotspots"][:8]:
            print(
                f"  - {hub['name']} ({hub['file']})  "
                f"[in: {hub['fan_in']}, out: {hub['fan_out']}]"
            )

    bridges = bridge_symbols(graph, top=5)
    if bridges:
        print("\nChokepoints (on the most call paths):")
        for b in bridges:
            print(f"  - {b['name']} ({b['file']})  [betweenness: {b['betweenness']:.0f}]")
    gaps = untested_hotspots(graph, top=5)
    if gaps:
        print("\nTest gaps (heavily used, no test reaches them):")
        for g in gaps:
            print(f"  - {g['name']} ({g['file']})  [in: {g['fan_in']}]")
    complex_fns = sorted((n for n in graph.nodes if n.complexity >= 10), key=lambda n: -n.complexity)[:5]
    if complex_fns:
        print("\nMost complex functions:")
        for n in complex_fns:
            print(f"  - {n.name} ({n.file}:{n.start_line})  [complexity: {n.complexity}]")

    if graph.cycles:
        print("\nCircular Call Groups:")
        for idx, comp in enumerate(graph.cycles[:5], start=1):
            print(f"  {idx}. " + " <-> ".join(comp[:5]))

    return 0


def _handle_export(
    root: Path,
    fmt: str,
    output: str | None,
    *,
    extra_ignores: list[str],
    title: str | None = None,
    source_url: str | None = None,
    embed_source: bool = False,
) -> int:
    normalized = {"md": "markdown", "mmd": "mermaid"}.get(fmt, fmt)
    graph = _scan(root, extra_ignores)
    if normalized == "site":
        if not output:
            print("Error: --format site needs an output directory: -o site/", file=sys.stderr)
            return 1
        try:
            meta = export_site(graph, Path(output), title=title, source_url=source_url, embed_source=embed_source)
        except (FileNotFoundError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Exported interactive site '{meta['title']}' to {output}/ (open index.html via any static host)")
        if not embed_source and not source_url:
            print("Tip: add --source-url https://github.com/<org>/<repo>/blob/<ref> or --embed-source for code previews.")
        return 0
    if normalized == "badge":
        rendered = render_badge(graph.stats()["health_score"])
    elif normalized in {"card", "story"}:
        rendered = render_card(graph, title=title, vertical=normalized == "story")
    elif normalized == "dot":
        rendered = graph.to_dot()
    elif normalized == "graphml":
        rendered = graph.to_graphml()
    elif normalized == "mermaid":
        rendered = graph.to_mermaid()
    elif normalized == "html":
        rendered = graph.to_html()
    elif normalized == "markdown":
        rendered = graph.to_markdown()
    else:
        rendered = json.dumps(graph.to_dict(), indent=2)

    if output:
        Path(output).write_text(rendered, encoding="utf-8")
        print(f"Exported {normalized} graph to {output}")
    else:
        print(rendered)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codeatlas",
        description="Zero-config local codebase architecture & call-graph visualizer.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command")

    p_scan = sub.add_parser("scan", help="Print an architectural call-graph summary in the terminal.")
    p_scan.add_argument("path", nargs="?", default=".", help="Target repository path (default: .)")

    p_serve = sub.add_parser("serve", help="Launch the interactive Svelte call-graph UI.")
    p_serve.add_argument("path", nargs="?", default=".", help="Target repository path (default: .)")
    p_serve.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=4173, help="Bind port (default: 4173)")
    p_serve.add_argument("--no-open", action="store_true", help="Do not automatically open the browser.")

    p_export = sub.add_parser("export", help="Export the call graph as JSON, Mermaid, HTML, or Markdown.")
    p_export.add_argument("path", nargs="?", default=".", help="Target repository path (default: .)")
    p_export.add_argument(
        "--format",
        choices=("json", "mermaid", "mmd", "html", "markdown", "md", "site", "badge", "card", "story", "dot", "graphml"),
        default="json",
        help=(
            "Output format (site = interactive static site for GitHub Pages, badge = SVG health badge, "
            "card = 1200x630 share image, story = 1080x1920 vertical image)"
        ),
    )
    p_export.add_argument("-o", "--output", default=None, help="Output file path (prints to stdout if omitted)")
    p_export.add_argument("--title", default=None, help="Site title (default: repository folder name)")
    p_export.add_argument(
        "--source-url",
        default=None,
        help="Link code previews to a hosted repo, e.g. https://github.com/org/repo/blob/main",
    )
    p_export.add_argument(
        "--embed-source", action="store_true", help="Include source files in the site for offline code previews"
    )

    p_impact = sub.add_parser("impact", help="Compute reverse-caller blast radius from git diff, files, or symbols.")
    p_impact.add_argument("path", nargs="?", default=".", help="Target repository path (default: .)")
    p_impact.add_argument("--diff", dest="git_ref", default=None, help="Git diff target/range (e.g. HEAD~1 or main...HEAD)")
    p_impact.add_argument("--file", dest="files", action="append", default=[], help="Changed file path (repeatable)")
    p_impact.add_argument("--symbol", dest="symbols", action="append", default=[], help="Changed symbol name/id (repeatable)")
    p_impact.add_argument("--depth", type=int, default=8, help="Max upstream traversal depth (default: 8)")
    p_impact.add_argument(
        "--format",
        choices=("text", "json", "markdown", "md", "pytest"),
        default="text",
        help="Output format (pytest = affected test node IDs, one per line: pytest $(codeatlas impact --format pytest))",
    )

    p_check = sub.add_parser("check", help="Run architectural CI checks (cycles, health score, boundary rules).")
    p_check.add_argument("path", nargs="?", default=".", help="Target repository path (default: .)")
    p_check.add_argument("--config", default=None, help="Path to .codeatlas.toml config file")
    p_check.add_argument("--baseline", default=None, help="Compare against a git ref and fail only on NEW regressions")
    p_check.add_argument("--baseline-json", default=None, help="Compare against a saved CodeAtlas JSON snapshot")
    p_check.add_argument("--max-cycles", type=int, default=None, help="Maximum allowed dependency cycles")
    p_check.add_argument("--min-health", type=int, default=None, help="Minimum required health score (0-100)")
    p_check.add_argument("--max-dead-ratio", type=float, default=None, help="Maximum allowed unreferenced callable ratio (0-1)")
    p_check.add_argument("--rule", dest="rules", action="append", default=[], help="Forbid edge FROM_GLOB:FORBID_GLOB (repeatable)")
    p_check.add_argument("--format", choices=("text", "json"), default="text", help="Output format")

    p_diff = sub.add_parser("diff", help="Compare current codebase architecture against a git ref or JSON baseline.")
    p_diff.add_argument("path", nargs="?", default=".", help="Target repository path (default: .)")
    p_diff.add_argument("--base", default="HEAD~1", help="Base git ref to compare against (default: HEAD~1)")
    p_diff.add_argument("--baseline-json", default=None, help="Compare against a saved CodeAtlas JSON snapshot instead of git")
    p_diff.add_argument("--config", default=None, help="Path to .codeatlas.toml config file")
    p_diff.add_argument("--rule", dest="rules", action="append", default=[], help="Forbid edge FROM_GLOB:FORBID_GLOB (repeatable)")
    p_diff.add_argument("--with-impact", action="store_true", help="Include reverse-caller blast radius in Markdown/JSON output")
    p_diff.add_argument("--format", choices=("text", "json", "markdown", "md"), default="text", help="Output format")
    p_diff.add_argument("--fail-on-new-cycles", action="store_true", help="Exit 2 if new circular dependencies were introduced")
    p_diff.add_argument("--fail-on-health-drop", action="store_true", help="Exit 2 if health score decreased")

    p_setup = sub.add_parser("setup", help="Register the CodeAtlas MCP server with Claude Code, Cursor or VS Code in this project.")
    # No `choices=` here: argparse before 3.14 rejects nargs="*" positionals with choices.
    p_setup.add_argument("clients", nargs="*", metavar="CLIENT",
                         help="claude, cursor, vscode or all (default: all)")
    p_setup.add_argument("--path", default=".", help="Project root (default: .)")
    p_setup.add_argument("--dry-run", action="store_true", help="Show what would be written")

    p_init = sub.add_parser("init", help="Write a starter .codeatlas.toml tuned to this repository.")
    p_init.add_argument("path", nargs="?", default=".", help="Target repository path (default: .)")
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing .codeatlas.toml")
    p_init.add_argument("--print", dest="print_only", action="store_true", help="Print the config instead of writing it")

    p_mcp = sub.add_parser("mcp", help="Start a zero-dependency stdio MCP server for AI coding agents.")
    p_mcp.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Target repository path (default: $CLAUDE_PROJECT_DIR if set, else the current directory)",
    )

    for scan_parser in (p_scan, p_serve, p_export, p_impact, p_check, p_diff, p_init, p_mcp):
        scan_parser.add_argument(
            "--ignore", action="append", default=[], metavar="PATTERN",
            help="Exclude a file or directory pattern from the scan (repeatable)",
        )

    return parser


def _configure_output() -> None:
    """Never crash on characters the console cannot show (Windows cp1252 consoles).

    Redirected output (`codeatlas export --format markdown > report.md`, CI logs) is written
    as UTF-8 so reports keep their arrows and dashes; an interactive console keeps its own
    encoding and replaces anything it cannot display.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if stream.isatty():
                reconfigure(errors="replace")
            else:
                reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_output()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    known_cmds = {"scan", "serve", "export", "impact", "check", "diff", "mcp", "init", "setup"}
    if not raw_argv or (not raw_argv[0].startswith("-") and raw_argv[0] not in known_cmds):
        raw_argv = ["scan", *raw_argv]

    parser = build_parser()
    args = parser.parse_args(raw_argv)

    if args.command == "setup":
        from .setup_clients import CLIENTS, apply

        requested = args.clients or ["all"]
        unknown = [c for c in requested if c not in {*CLIENTS, "all"}]
        if unknown:
            print(f"Error: unknown client(s) {', '.join(unknown)}; choose from claude, cursor, vscode, all", file=sys.stderr)
            return 2
        chosen = list(CLIENTS) if "all" in requested else list(dict.fromkeys(requested))
        try:
            for line in apply(Path(args.path), chosen, dry_run=args.dry_run):
                print(line)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if not args.dry_run:
            print("Restart your agent (or reload MCP servers) to pick up CodeAtlas.")
        return 0
    if args.command == "mcp" and args.path is None:
        args.path = os.environ.get("CLAUDE_PROJECT_DIR") or "."
    target = Path(args.path)
    if not target.exists():
        print(f"Error: path does not exist: {target}", file=sys.stderr)
        return 1

    config_path = getattr(args, "config", None)
    try:
        cfg = load_config(
            target,
            Path(config_path) if config_path else None,
            scan_only=args.command == "init",
        )
        for raw_rule in getattr(args, "rules", []):
            cfg.rules.append(parse_rule_spec(raw_rule))
    except (FileNotFoundError, ValueError) as exc:
        if args.command != "init" or not args.force:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        cfg = AtlasConfig()
        print(f"Using command-line scan exclusions only. {exc}", file=sys.stderr)
    extra_ignores = [_strip_dot_slash(pattern) for pattern in [*cfg.scan_ignores, *args.ignore]]

    if args.command == "init":
        scan_ignores = list(dict.fromkeys(extra_ignores))
        graph = _scan(target, scan_ignores)
        if args.print_only:
            print(render_config(graph, scan_ignores=scan_ignores))
            return 0
        path, written = write_config(graph, target, force=args.force, scan_ignores=scan_ignores)
        if not written:
            print(f"{path} already exists (use --force to overwrite, --print to preview).", file=sys.stderr)
            return 1
        rules = suggest_rules(graph)
        print(f"Wrote {path} with today's baseline" + (f" and {len(rules)} suggested boundary rule(s)." if rules else "."))
        print("Next: codeatlas check .   (or in CI: codeatlas check . --baseline origin/main)")
        return 0

    if args.command == "scan":
        return _print_summary(target, extra_ignores)
    if args.command == "export":
        return _handle_export(
            target,
            args.format,
            args.output,
            extra_ignores=extra_ignores,
            title=args.title,
            source_url=args.source_url,
            embed_source=args.embed_source,
        )
    if args.command == "impact":
        if args.git_ref:
            try:
                validate_git_ref(args.git_ref)
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
        graph = _scan(target, extra_ignores)
        impact = compute_impact(
            graph,
            changed_files=args.files or None,
            symbol_queries=args.symbols or None,
            git_ref=args.git_ref,
            use_git=not bool(args.files or args.symbols) or bool(args.git_ref),
            max_depth=max(1, min(20, args.depth)),
        )
        fmt = {"md": "markdown"}.get(args.format, args.format)
        if fmt == "pytest":
            for node_id in pytest_node_ids(impact, graph):
                print(node_id)
        elif fmt == "json":
            print(dump_json(impact))
        elif fmt == "markdown":
            print(format_impact_markdown(impact))
        else:
            print(format_impact_text(impact))
        return 0
    if args.command == "check":
        if args.max_cycles is not None:
            cfg.max_cycles = args.max_cycles
        if args.min_health is not None:
            cfg.min_health = args.min_health
        if args.max_dead_ratio is not None:
            cfg.max_dead_ratio = args.max_dead_ratio

        graph = _scan(target, extra_ignores)
        if args.baseline_json or args.baseline:
            try:
                if args.baseline_json:
                    base_graph = load_graph_from_json(Path(args.baseline_json))
                    base_label = args.baseline_json
                else:
                    base_graph = scan_git_ref(target, args.baseline, extra_ignores=extra_ignores)
                    base_label = args.baseline
            except (FileNotFoundError, ValueError) as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            res = evaluate_baseline_check(base_graph, graph, cfg, base_label=base_label)
        else:
            res = evaluate_check(graph, cfg)

        if args.format == "json":
            print(dump_json(res))
        else:
            print(format_check_text(res))
        return 0 if res["passed"] else 2
    if args.command == "diff":
        try:
            if args.baseline_json:
                base_graph = load_graph_from_json(Path(args.baseline_json))
                base_label = args.baseline_json
            else:
                base_graph = scan_git_ref(target, args.base, extra_ignores=extra_ignores)
                base_label = args.base
        except (FileNotFoundError, ValueError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        head_graph = _scan(target, extra_ignores)
        diff_res = compare_graphs(base_graph, head_graph, config=cfg, base_label=base_label)
        impact_res = None
        if args.with_impact:
            impact_res = compute_impact(
                head_graph,
                git_ref=None if args.baseline_json else args.base,
                use_git=not bool(args.baseline_json),
            )
            diff_res["impact"] = impact_res

        fmt = {"md": "markdown"}.get(args.format, args.format)
        if fmt == "json":
            print(dump_json(diff_res))
        elif fmt == "markdown":
            print(format_diff_markdown(diff_res, impact=impact_res))
        else:
            print(format_diff_text(diff_res))

        failed = (
            (args.fail_on_new_cycles and len(diff_res["new_cycles"]) > 0)
            or (args.fail_on_health_drop and diff_res["health_delta"] < 0)
            or len(diff_res["new_rule_violations"]) > 0
        )
        return 2 if failed else 0
    if args.command == "mcp":
        return serve_mcp_stdio(target, extra_ignores=extra_ignores)
    if args.command == "serve":
        graph = _scan(target, extra_ignores)
        try:
            serve_graph(
                target,
                graph,
                host=args.host,
                port=args.port,
                open_browser=not args.no_open,
                extra_ignores=extra_ignores,
            )
        except RuntimeError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
