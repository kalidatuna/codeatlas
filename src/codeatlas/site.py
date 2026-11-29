"""Static, shareable exports: interactive site (for GitHub Pages) and SVG health badge."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .models import CodeGraph

WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_EMBED_FILE_BYTES = 1_000_000
MAX_EMBED_TOTAL_BYTES = 40_000_000
_STATIC_META = '<meta name="codeatlas-static" content="1" />'


def export_site(
    graph: CodeGraph,
    out_dir: Path,
    *,
    title: str | None = None,
    source_url: str | None = None,
    embed_source: bool = False,
) -> dict[str, Any]:
    """Write a self-contained interactive call-graph site (no server needed) into `out_dir`.

    The local absolute path of the scanned repo is never written: the site shows `title`
    (default: the folder name) instead. Source code is only included with `embed_source`.
    """
    if not (WEB_DIR / "index.html").is_file():
        raise FileNotFoundError("CodeAtlas web UI bundle is missing; reinstall the package.")
    if source_url and not source_url.startswith(("https://", "http://")):
        raise ValueError("--source-url must be an http(s) URL, e.g. https://github.com/org/repo/blob/main")

    out_dir.mkdir(parents=True, exist_ok=True)
    assets = out_dir / "assets"
    if assets.is_dir():
        shutil.rmtree(assets)
    shutil.copytree(WEB_DIR / "assets", assets)

    index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    if _STATIC_META not in index_html:
        index_html = index_html.replace("<head>", f"<head>\n    {_STATIC_META}", 1)
    (out_dir / "index.html").write_text(index_html, encoding="utf-8")

    root_path = Path(graph.root)
    display = title or root_path.name or "repository"
    payload = graph.to_dict()
    payload["root"] = display
    embedded = False

    if embed_source:
        sources: dict[str, str] = {}
        total = 0
        for f in graph.files:
            path = root_path / f.path
            try:
                if path.stat().st_size > MAX_EMBED_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            total += len(text)
            if total > MAX_EMBED_TOTAL_BYTES:
                break
            sources[f.path] = text
        (out_dir / "sources.json").write_text(json.dumps(sources), encoding="utf-8")
        embedded = True
    else:
        stale = out_dir / "sources.json"
        if stale.is_file():
            stale.unlink()

    payload["site"] = {
        "title": display,
        "source_url": source_url,
        "embedded_source": embedded,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "codeatlas_version": __version__,
    }
    (out_dir / "graph.json").write_text(json.dumps(payload), encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    return payload["site"]


def health_color(score: int) -> str:
    if score >= 90:
        return "#4c1"
    if score >= 75:
        return "#97ca00"
    if score >= 60:
        return "#dfb317"
    if score >= 40:
        return "#fe7d37"
    return "#e05d44"


def render_badge(score: int, label: str = "architecture") -> str:
    """Render a shields.io-style flat SVG badge, e.g. `architecture | 92/100`."""
    value = f"{score}/100"
    # Verdana 11px averages ~6.5px per character; good enough for a static badge.
    lw = int(len(label) * 6.5) + 12
    vw = int(len(value) * 6.8) + 12
    total = lw + vw
    color = health_color(score)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total}" height="20" role="img" '
        f'aria-label="{label}: {value}"><title>{label}: {value}</title>'
        f'<linearGradient id="s" x2="0" y2="100%"><stop offset="0" stop-color="#bbb" stop-opacity=".1"/>'
        f'<stop offset="1" stop-opacity=".1"/></linearGradient>'
        f'<clipPath id="r"><rect width="{total}" height="20" rx="3" fill="#fff"/></clipPath>'
        f'<g clip-path="url(#r)"><rect width="{lw}" height="20" fill="#555"/>'
        f'<rect x="{lw}" width="{vw}" height="20" fill="{color}"/>'
        f'<rect width="{total}" height="20" fill="url(#s)"/></g>'
        f'<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" '
        f'font-size="110" text-rendering="geometricPrecision">'
        f'<text x="{lw * 5}" y="150" fill="#010101" fill-opacity=".3" transform="scale(.1)">{label}</text>'
        f'<text x="{lw * 5}" y="140" transform="scale(.1)">{label}</text>'
        f'<text x="{(lw + vw / 2) * 10:.0f}" y="150" fill="#010101" fill-opacity=".3" transform="scale(.1)">{value}</text>'
        f'<text x="{(lw + vw / 2) * 10:.0f}" y="140" transform="scale(.1)">{value}</text></g></svg>'
    )


def _esc(text: str) -> str:
    return (
        str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def card_data(graph: CodeGraph, title: str | None = None) -> dict[str, Any]:
    st = graph.stats()
    callables = [n for n in graph.nodes if n.kind != "class"]
    return {
        "title": title or Path(graph.root).name or "repository",
        "files": st["total_files"],
        "lines": sum(f.lines for f in graph.files),
        "functions": len(callables),
        "edges": st["total_edges"],
        "cycles": st["cycle_count"],
        "unreferenced": st["unreferenced_count"],
        "health": st["health_score"],
        "languages": sorted(st["languages"].items(), key=lambda kv: -kv[1])[:4],
        # "Most called" means fan-in: a test calling 50 helpers is not a hub.
        "hubs": [
            {"name": n.name, "file": n.file, "fan_in": n.fan_in, "fan_out": n.fan_out}
            for n in sorted(callables, key=lambda n: n.fan_in, reverse=True)[:3]
            if n.fan_in > 0
        ],
    }


def render_card(graph: CodeGraph, title: str | None = None, vertical: bool = False) -> str:
    """Shareable "architecture X-ray" image: 1200x630 social card or 1080x1920 story (SVG)."""
    d = card_data(graph, title)
    w, h = (1080, 1920) if vertical else (1200, 630)
    color = health_color(d["health"])
    font = "Inter, 'Segoe UI', Helvetica, Arial, sans-serif"
    mono = "'JetBrains Mono', Menlo, Consolas, monospace"
    tiles = [
        (f"{d['files']:,}", "files"),
        (f"{d['functions']:,}", "functions"),
        (f"{d['edges']:,}", "call edges"),
        (f"{d['cycles']}", "circular deps"),
        (f"{d['unreferenced']}", "unreferenced"),
    ]
    langs = " · ".join(f"{k} {v}" for k, v in d["languages"][:3])
    max_in = max([hub["fan_in"] for hub in d["hubs"]] + [1])
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<defs><radialGradient id="bg" cx="50%" cy="35%" r="80%"><stop offset="0" stop-color="#0f1b33"/>'
        '<stop offset="1" stop-color="#020617"/></radialGradient></defs>',
        f'<rect width="{w}" height="{h}" fill="url(#bg)"/>',
    ]
    # Faint constellation of nodes and edges in the background (deterministic).
    seed = sum(ord(c) for c in d["title"]) or 7
    pts = []
    for i in range(46):
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        x = seed % w
        seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
        y = seed % h
        pts.append((x, y))
    for i in range(len(pts) - 1):
        if i % 3 != 2:
            (x1, y1), (x2, y2) = pts[i], pts[i + 1]
            out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#1e3a5f" stroke-opacity=".35"/>')
    for x, y in pts:
        out.append(f'<circle cx="{x}" cy="{y}" r="3" fill="#38bdf8" fill-opacity=".18"/>')

    pad = 72 if vertical else 64
    if vertical:
        y = 230
        out.append(f'<text x="{pad}" y="{y}" fill="#38bdf8" font-family="{font}" font-size="44" font-weight="700">◈ CodeAtlas X-ray</text>')
        y += 110
        out.append(f'<text x="{pad}" y="{y}" fill="#f8fafc" font-family="{font}" font-size="76" font-weight="800">{_esc(d["title"][:22])}</text>')
        y += 60
        out.append(f'<text x="{pad}" y="{y}" fill="#94a3b8" font-family="{mono}" font-size="30">{_esc(str(format(d["lines"], ",")) + " lines · " + langs)}</text>')
        # health ring
        cx, cy, r = w // 2, 760, 190
        circ = 2 * 3.14159 * r
        out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#1e293b" stroke-width="34"/>')
        out.append(
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="34" stroke-linecap="round" '
            f'stroke-dasharray="{circ * d["health"] / 100:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})"/>'
        )
        out.append(f'<text x="{cx}" y="{cy + 30}" text-anchor="middle" fill="#f8fafc" font-family="{font}" font-size="120" font-weight="800">{d["health"]}</text>')
        out.append(f'<text x="{cx}" y="{cy + 90}" text-anchor="middle" fill="#94a3b8" font-family="{font}" font-size="34">architecture health</text>')
        y = 1030
        for i, (val, label) in enumerate(tiles):
            col, row = i % 2, i // 2
            tx = pad + col * 480
            ty = y + row * 160
            warn = label in {"circular deps", "unreferenced"} and val not in {"0"}
            tw = 930 if i == len(tiles) - 1 and len(tiles) % 2 else 450
            out.append(f'<rect x="{tx}" y="{ty}" width="{tw}" height="140" rx="18" fill="#0f172a" stroke="#1e293b"/>')
            out.append(f'<text x="{tx + 28}" y="{ty + 76}" fill="{"#fb923c" if warn else "#f8fafc"}" font-family="{font}" font-size="58" font-weight="800">{val}</text>')
            out.append(f'<text x="{tx + 28}" y="{ty + 118}" fill="#94a3b8" font-family="{font}" font-size="28">{label}</text>')
        y = 1560
        if d["hubs"]:
            out.append(f'<text x="{pad}" y="{y}" fill="#94a3b8" font-family="{font}" font-size="30" font-weight="600">MOST CALLED</text>')
            for i, hub in enumerate(d["hubs"]):
                hy = y + 36 + i * 64
                bw = int(560 * hub["fan_in"] / max_in)
                out.append(f'<rect x="{pad}" y="{hy}" width="{bw}" height="40" rx="8" fill="#38bdf8" fill-opacity=".28"/>')
                out.append(f'<text x="{pad + 14}" y="{hy + 29}" fill="#e2e8f0" font-family="{mono}" font-size="28">{_esc(hub["name"][:24])}()</text>')
                out.append(f'<text x="{w - pad}" y="{hy + 29}" text-anchor="end" fill="#94a3b8" font-family="{mono}" font-size="28">×{hub["fan_in"]}</text>')
        out.append(f'<text x="{w // 2}" y="{h - 48}" text-anchor="middle" fill="#64748b" font-family="{mono}" font-size="30">pip install codeatlas-viz</text>')
    else:
        out.append(f'<text x="{pad}" y="92" fill="#38bdf8" font-family="{font}" font-size="30" font-weight="700">◈ CodeAtlas X-ray</text>')
        out.append(f'<text x="{pad}" y="170" fill="#f8fafc" font-family="{font}" font-size="64" font-weight="800">{_esc(d["title"][:28])}</text>')
        out.append(f'<text x="{pad}" y="214" fill="#94a3b8" font-family="{mono}" font-size="24">{_esc(str(format(d["lines"], ",")) + " lines · " + langs)}</text>')
        for i, (val, label) in enumerate(tiles):
            tx = pad + i * 214
            warn = label in {"circular deps", "unreferenced"} and val != "0"
            out.append(f'<rect x="{tx}" y="262" width="196" height="122" rx="14" fill="#0f172a" stroke="#1e293b"/>')
            out.append(f'<text x="{tx + 20}" y="328" fill="{"#fb923c" if warn else "#f8fafc"}" font-family="{font}" font-size="44" font-weight="800">{val}</text>')
            out.append(f'<text x="{tx + 20}" y="364" fill="#94a3b8" font-family="{font}" font-size="21">{label}</text>')
        cx, cy, r = w - 150, 140, 70
        circ = 2 * 3.14159 * r
        out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="#1e293b" stroke-width="16"/>')
        out.append(
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="16" stroke-linecap="round" '
            f'stroke-dasharray="{circ * d["health"] / 100:.1f} {circ:.1f}" transform="rotate(-90 {cx} {cy})"/>'
        )
        out.append(f'<text x="{cx}" y="{cy + 18}" text-anchor="middle" fill="#f8fafc" font-family="{font}" font-size="50" font-weight="800">{d["health"]}</text>')
        out.append(f'<text x="{cx}" y="{cy + 108}" text-anchor="middle" fill="#94a3b8" font-family="{font}" font-size="20">health</text>')
        if d["hubs"]:
            out.append(f'<text x="{pad}" y="440" fill="#94a3b8" font-family="{font}" font-size="20" font-weight="600">MOST CALLED</text>')
            for i, hub in enumerate(d["hubs"]):
                hy = 458 + i * 44
                bw = int(520 * hub["fan_in"] / max_in)
                out.append(f'<rect x="{pad}" y="{hy}" width="{bw}" height="32" rx="6" fill="#38bdf8" fill-opacity=".28"/>')
                out.append(f'<text x="{pad + 12}" y="{hy + 23}" fill="#e2e8f0" font-family="{mono}" font-size="20">{_esc(hub["name"][:30])}()</text>')
                out.append(f'<text x="{pad + 540}" y="{hy + 23}" fill="#94a3b8" font-family="{mono}" font-size="20">×{hub["fan_in"]}</text>')
        out.append(f'<text x="{w - pad}" y="{h - 44}" text-anchor="end" fill="#64748b" font-family="{mono}" font-size="22">pip install codeatlas-viz</text>')
    out.append("</svg>")
    return "".join(out)
