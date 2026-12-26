# AGENTS.md

## Overview

Compatibility layer for some basic operations to allow painless operation in PyOdide and Python pre-releases

## Commands

```bash
uv sync --all-extras          # setup
uv run pytest                 # tests
uv run ruff check . && uv run ruff format --check .
uv run ty check               # type check (warnings fail too)
uv run mknodes build          # docs (README + auto-generated pages)
uv build
```

The pre-commit hooks run ruff, ty and the commit-message check; the tests run in the
pre-push hook (`prek install` sets up both).

## Package `__init__`: lazy exports

`anyenv/__init__.py` loads nothing eagerly: `anyenv._lazy.lazy_exports` gives it a module
`__getattr__` that imports a name's source module on first access (works on 3.14; no
`__lazy_modules__` needed). Many repos import anyenv, so keep `import anyenv` and
`import anyenv.json_tools` light.

- A new top-level export goes in three places: the `if TYPE_CHECKING:` imports, the
  `lazy_exports` table and `__all__`. `tests/test_lazy_imports.py` checks that they agree,
  that every name in `tests/public_api_snapshot.json` (the public names of the eager
  3.1.1 `__init__`) still resolves, and the import footprint of `import anyenv`.
- `anyenv.download` is the `download()` function; the HTTP layer lives in `anyenv.http`
  (renamed from `anyenv.download` in 4.0.0, so the names no longer clash).
- Submodules must import standalone (no reliance on an import order): tested too.

## HTTP layer (`src/anyenv/http/`)

- One stack: httpx2 (preferred) or legacy httpx (`httpx_backend/module.py` picks the
  flavour); under Pyodide the client gets the fetch transport (`httpx_backend/js_transport.py`).
- `session.py`: `HttpSession` (one client, `base_url`, headers only to `base_url`) and
  `http_session()`, which sets a `ContextVar` so the helpers in `functional.py` use the open
  session. Without one, each helper call opens its own client (`session_for`). The `*_sync`
  helpers run with no session (`without_session`): their loop can't use another loop's client.
- `base.py`: `HttpResponse`, a thin wrapper with sync accessors (`text`, `content`, `json()`).
- Caching: hishel only (`httpx_backend/cache.py`); keys are hashes that include the request's
  headers. The request itself is not stored, except for its method and,
  after a redirect, the final URL without credentials and signatures.
- Tests run against local servers; `httpx_flavour` (tests/conftest.py) runs a test per
  installed flavour.

## Pyodide

- Supported Pyodide version: **314.x** (Python 3.14; checked against 314.0.8). Older 0.x
  releases are not supported (`requires-python = ">=3.14"`).
- Detection uses `sys.platform == "emscripten"`; HTTP goes through `httpx_backend/js_transport.py`
  (`js.fetch`, `js.AbortController`, `pyodide.ffi.to_js`), and package installation uses
  `micropip`.
- Try it in a browser using the Pyodide console (<https://pyodide.org/en/stable/console.html>):

  ```python
  import micropip

  await micropip.install(["anyenv", "httpx2"])
  import anyenv

  await anyenv.get_json("https://httpbin.org/get")
  ```

## Specs

Protocols / APIs this project implements (keep the Targets column up to date when touching
protocol code). Write "unpinned (tracks latest)" if no version is targeted.

| Spec | URL | Targets | Code | Update check |
|---|---|---|---|---|
