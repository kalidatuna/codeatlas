"""pytest plugin that records real caller -> callee pairs while a project's tests run.

Usage (from the target repository):
    CODEATLAS_TRACE_ROOT=src CODEATLAS_TRACE_OUT=/tmp/runtime_edges.json \
        python -m pytest -p trace_calls tests      # with bench/ on PYTHONPATH

Only calls where both the caller and the callee are defined under CODEATLAS_TRACE_ROOT are
kept. Comprehensions, lambdas and generator bodies are attributed to the enclosing function.
These pairs are ground truth for recall: every one of them really happened.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path

_ROOT = Path(os.environ.get("CODEATLAS_TRACE_ROOT", ".")).resolve()
_OUT = Path(os.environ.get("CODEATLAS_TRACE_OUT", "runtime_edges.json"))
_PREFIX = str(_ROOT) + os.sep
_edges: dict[tuple, int] = {}


def _real_frame(frame):
    """Skip comprehension / lambda / genexpr frames: they belong to their enclosing function."""
    while frame is not None and frame.f_code.co_name.startswith("<") and frame.f_code.co_name != "<module>":
        frame = frame.f_back
    return frame


def _profile(frame, event, arg):
    if event != "call":
        return
    code = frame.f_code
    if not code.co_filename.startswith(_PREFIX) or code.co_name.startswith("<"):
        return
    caller = _real_frame(frame.f_back)
    if caller is None or not caller.f_code.co_filename.startswith(_PREFIX):
        return
    ccode = caller.f_code
    if ccode.co_name == "<module>":
        return
    key = (
        os.path.relpath(ccode.co_filename, _ROOT), ccode.co_firstlineno, getattr(ccode, "co_qualname", ccode.co_name),
        os.path.relpath(code.co_filename, _ROOT), code.co_firstlineno, getattr(code, "co_qualname", code.co_name),
        frame.f_back.f_lineno if frame.f_back is not None else 0,
    )
    _edges[key] = _edges.get(key, 0) + 1


def pytest_configure(config):
    sys.setprofile(_profile)
    threading.setprofile(_profile)


def pytest_unconfigure(config):
    sys.setprofile(None)
    threading.setprofile(None)
    rows = [
        {
            "caller_file": k[0].replace(os.sep, "/"), "caller_line": k[1], "caller": k[2],
            "callee_file": k[3].replace(os.sep, "/"), "callee_line": k[4], "callee": k[5],
            "call_line": k[6], "count": n,
        }
        for k, n in _edges.items()
    ]
    _OUT.write_text(json.dumps(rows, indent=1), encoding="utf-8")
