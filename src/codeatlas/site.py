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
