# Accuracy benchmark

How CodeAtlas measures its own call-graph accuracy on real Python projects.

| Project | Recall (runtime calls found) | Precision (edges confirmed by Jedi) |
|---|---|---|
| pallets/flask | 501 / 570 = **87.9%** | 392 / 394 = **99.5%** |
| pallets/click | 1,388 / 1,533 = **90.5%** | 952 / 960 = **99.2%** |

Measured on 2026-11-29 with CodeAtlas 0.8.0, Flask and Click `main`, Python 3.14. Before 0.8.0 the same benchmark gave 67.7% / 88.9% on Flask and 65.0% / 98.4% on Click.

## What the numbers mean

- **Recall** uses ground truth from running the project's own test suite: `trace_calls.py` records every call where both caller and callee are defined in the repo. Only calls whose callee name appears at the call site count ("syntactic" calls). Framework callbacks (a registered view called by the framework, decorators, dunder methods, properties) are reported separately: no static call-graph tool can see them as calls, and counting them would only make every tool look worse.
- **Precision** checks every CodeAtlas edge with [Jedi](https://github.com/davidhalter/jedi), the engine behind "go to definition" in many editors. An edge is *confirmed* when Jedi resolves a call site in the caller to the callee (or to a base method whose override CodeAtlas also links, i.e. virtual dispatch), *contradicted* when Jedi resolves every such call site somewhere else, and *unknown* when Jedi cannot decide (very common for untyped pytest fixtures). Precision = confirmed / (confirmed + contradicted); the unknown count is always printed next to it.

## Reproduce

```bash
python -m venv .bench && . .bench/bin/activate
pip install -e /path/to/codeatlas "jedi==0.19.2" pytest
git clone --depth 1 https://github.com/pallets/flask && pip install -e flask
# Jedi ships outdated third-party stubs (e.g. an old Flask); remove them so it reads the real sources:
rm -rf .bench/lib/python3*/site-packages/jedi/third_party/typeshed/third_party

cd flask
CODEATLAS_TRACE_ROOT=$PWD CODEATLAS_TRACE_OUT=/tmp/flask_runtime.json \
  PYTHONPATH=/path/to/codeatlas/bench python -m pytest -p trace_calls tests
cd ..
python /path/to/codeatlas/bench/accuracy.py flask /tmp/flask_runtime.json
```

`accuracy.py` prints recall per call syntax (`self.x()`, `obj.x()`, `super().x()`, ...), sample misses and every contradicted edge, which is how the 0.8.0 resolver work was driven.
