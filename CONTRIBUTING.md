# Contributing to CodeAtlas

Thanks for helping! CodeAtlas is small on purpose: the CLI uses only the Python standard library, so most changes are a single analyzer or resolver function plus a test.

## Setup

```bash
git clone https://github.com/kutyfuty/codeatlas && cd codeatlas
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                       # ~2 seconds
```

UI changes (Svelte 5, `frontend/`): `cd frontend && npm ci && npm run dev` (proxies `/api` to a running `codeatlas serve`), then `npm run build` and commit the regenerated `src/codeatlas/web/` bundle.

## Where things live

| Path | What it does |
|---|---|
| `src/codeatlas/analyzers/python_analyzer.py` | Python `ast` walk: symbols, call kinds, references |
| `src/codeatlas/analyzers/js_analyzer.py` | JS/TS/Svelte structural parser |
| `src/codeatlas/analyzers/c_family_analyzer.py` | Go, Rust, Java, C, C++ structural parser |
| `src/codeatlas/analyzers/base.py` | `ParsedFile`: what every analyzer returns |
| `src/codeatlas/scanner.py` | Walks the repo, resolves calls to symbols, builds the graph |
| `src/codeatlas/analysis.py` | Impact (blast radius), rules, baseline diff, git helpers |
| `src/codeatlas/mcp_server.py` | MCP tools |
| `src/codeatlas/server.py` / `site.py` | Local UI server, static site and badge export |

## Adding or improving a language

1. Return a `ParsedFile` from your analyzer. Set `split_calls=True` if you can tell bare calls (`f()`) from member calls (`obj.f()`, `self.f()`); the resolver then never confuses functions and methods.
2. Add a test with a tiny repo in `tmp_path` that asserts the exact edges you expect (see `tests/test_v042_fixes.py`).
3. Try it on a real project and paste the before/after `codeatlas scan` summary in the PR.

## Reporting a wrong edge

The most useful bug report is a minimal snippet: "this code produces edge A → B but A never calls B" (or the reverse). False edges and missed edges are equally welcome.

## Pull requests

- Keep PRs focused; one analyzer or one fix per PR is perfect.
- `pytest` and `codeatlas check . --max-cycles 0 --min-health 85` must pass (CI runs both).
- You'll get a first review within a couple of days.
