# AnyEnv

[![PyPI License](https://img.shields.io/pypi/l/anyenv.svg)](https://pypi.org/project/anyenv/)
[![Package status](https://img.shields.io/pypi/status/anyenv.svg)](https://pypi.org/project/anyenv/)
[![Monthly downloads](https://img.shields.io/pypi/dm/anyenv.svg)](https://pypi.org/project/anyenv/)
[![Distribution format](https://img.shields.io/pypi/format/anyenv.svg)](https://pypi.org/project/anyenv/)
[![Wheel availability](https://img.shields.io/pypi/wheel/anyenv.svg)](https://pypi.org/project/anyenv/)
[![Python version](https://img.shields.io/pypi/pyversions/anyenv.svg)](https://pypi.org/project/anyenv/)
[![Implementation](https://img.shields.io/pypi/implementation/anyenv.svg)](https://pypi.org/project/anyenv/)
[![Releases](https://img.shields.io/github/downloads/phil65/anyenv/total.svg)](https://github.com/phil65/anyenv/releases)
[![Github Contributors](https://img.shields.io/github/contributors/phil65/anyenv)](https://github.com/phil65/anyenv/graphs/contributors)
[![Github Forks](https://img.shields.io/github/forks/phil65/anyenv)](https://github.com/phil65/anyenv/forks)
[![Github Issues](https://img.shields.io/github/issues/phil65/anyenv)](https://github.com/phil65/anyenv/issues)
[![Github Issues](https://img.shields.io/github/issues-pr/phil65/anyenv)](https://github.com/phil65/anyenv/pulls)
[![Github Watchers](https://img.shields.io/github/watchers/phil65/anyenv)](https://github.com/phil65/anyenv/watchers)
[![Github Stars](https://img.shields.io/github/stars/phil65/anyenv)](https://github.com/phil65/anyenv/stars)
[![Github Repository size](https://img.shields.io/github/repo-size/phil65/anyenv)](https://github.com/phil65/anyenv)
[![Github last commit](https://img.shields.io/github/last-commit/phil65/anyenv)](https://github.com/phil65/anyenv/commits)
[![Github release date](https://img.shields.io/github/release-date/phil65/anyenv)](https://github.com/phil65/anyenv/releases)
[![Github language count](https://img.shields.io/github/languages/count/phil65/anyenv)](https://github.com/phil65/anyenv)
[![Github commits this month](https://img.shields.io/github/commit-activity/m/phil65/anyenv)](https://github.com/phil65/anyenv)
[![Package status](https://codecov.io/gh/phil65/anyenv/branch/main/graph/badge.svg)](https://codecov.io/gh/phil65/anyenv/)
[![PyUp](https://pyup.io/repos/github/phil65/anyenv/shield.svg)](https://pyup.io/repos/github/phil65/anyenv/)

[Read the documentation!](https://phil65.github.io/anyenv/)

## Overview

AnyEnv is a compatibility layer for basic operations that works the same in CPython,
Pyodide and Python pre-releases: HTTP requests and downloads, JSON and TOML with the best
installed backend, running async code from sync code and back, threads, processes,
package installation and shell commands for the platform at hand.

`import anyenv` is cheap: the package loads each helper on first use.

## Getting Started

Install anyenv with its HTTP extra. HTTP goes through
[httpx2](https://github.com/pydantic/httpx2), pydantic's maintained fork of httpx:

```bash
pip install "anyenv[httpx2]"  # recommended
pip install "anyenv[httpx]"  # legacy: original httpx, kept for compatibility
```

When both are installed, `httpx2` is used. anyenv itself never needs the legacy `httpx`
package once `httpx2` is installed. Under Pyodide (`sys.platform == "emscripten"`), the
client sends its requests through the browser's `fetch`.


## HTTP

```python
import anyenv

# GET: the response's body is read already, its accessors are plain attributes
response = await anyenv.get("https://api.example.com/data")
print(response.status_code, response.reason, response.headers["Content-Type"])  # case-insensitive
print(response.text)  # str
print(response.content)  # bytes
print(response.json())  # parsed JSON
user = response.validated_json(User)  # validated (pydantic models, dataclasses, ...)

# The body directly
data = await anyenv.get_json("https://api.example.com/users")
text = await anyenv.get_text("https://example.com/page.html")
blob = await anyenv.get_bytes("https://example.com/image.png")

# POST
response = await anyenv.post("https://api.example.com/create", json={"name": "test"})
result = await anyenv.post_json("https://api.example.com/api", {"key": "value"})

# Downloads (written to <path>.<random>.part, renamed when complete)
await anyenv.download("https://example.com/file.zip", "file.zip", progress_callback=print)

# Authentication: bearer (default), basic, a header or a query parameter
data = await anyenv.get_json(url, api_key=token)
data = await anyenv.get_json(url, api_key=key, auth_type="header", auth_header_name="X-Key")
```

By default, every request and `http_session()` uses `DEFAULT_TIMEOUT` (30 s per operation,
with connect limited to 10 s; for `download()`, the read timeout applies per read so large
downloads keep working). Pass `timeout=<seconds>` to override or `timeout=None` to disable
timeouts altogether; inside an `http_session()`, omitting `timeout` uses the session's timeout.

### Sessions: one client for many requests

Without a session, every call opens (and closes) its own client: a new TCP and TLS
connection per request. `http_session()` keeps one client open; while it is, the helpers
above use it too, also when a library you call uses them:

```python
async with anyenv.http_session(base_url="https://api.github.com", timeout=30) as s:
    repo = await s.get_json("/repos/phil65/anyenv")  # relative to base_url
    issues = await anyenv.get_json("/repos/phil65/anyenv/issues")  # same client
```

- `base_url` resolves relative URLs; `headers` go with every request to `base_url`
  (without a `base_url`: with every request through the session).
- Sessions nest: the innermost open one is used; leaving it restores the outer one.
  Tasks started inside a session inherit it (a `ContextVar`); other tasks don't see it.
- A helper call asking for other cache settings than the session's (`cache=`,
  `cache_dir=`, `cache_ttl=`) uses a client of its own, with the session's `base_url`,
  headers and other settings. (It doesn't see a session's `"memory"` cache.)
- The session object has the same methods: `request`, `get`, `post`, `get_json`,
  `get_text`, `get_bytes`, `post_json`, `download`.

### Caching

Responses can be cached with [hishel](https://github.com/karpetrosyan/hishel), for a TTL
anyenv sets (servers' `Cache-Control: max-age=0` is ignored). Entries are keyed by URL and
request headers, credentials included: one API key's response is never served for another.

```python
data = await anyenv.get_json(url, cache=True, cache_ttl="1d")  # SQLite file in the user cache dir
async with anyenv.http_session(cache=True, cache_backend="memory"):  # for the session only
    ...
```

### Synchronous versions

Every helper has a `*_sync` counterpart (`get_sync`, `get_json_sync`, `download_sync`, ...)
with the same options. Each call runs on an event loop of its own, with its own client
(also inside an `http_session` block).

### Error handling

```python
from anyenv import HttpError, RequestError, ResponseError

try:
    response = await anyenv.get("https://api.example.com/data")
except RequestError as e:  # connection failed, timeout
    print(f"Request failed: {e}")
except ResponseError as e:  # 4xx / 5xx; e.response has the body
    print(f"Server error {e.status_code}: {e.response.text}")
```

### Migrating from 3.x

anyenv 4.0 moves the HTTP layer from `anyenv.download` to `anyenv.http` (for example
`anyenv.http.session`, `anyenv.http.http_types`). The top-level names (`anyenv.download()`,
`anyenv.HttpSession`, ...) are unchanged; only deep imports need the new path.

### Migrating from 2.x

anyenv 3.0 has one HTTP stack (httpx) and synchronous response accessors:

| 2.x | 3.0 |
|---|---|
| `await r.text()`, `await r.json()`, `await r.bytes()` | `r.text`, `r.json()`, `r.content` |
| `await r.validated_json(T)` | `r.validated_json(T)` |
| `backend=...`, `get_backend()`, `HttpBackend`, `BackendType` | gone: httpx2 (or httpx) only |
| `anyenv[aiohttp]`, the pyodide backend | gone: `anyenv[httpx2]`; Pyodide uses `fetch` through httpx |
| `Session`, `backend.create_session()` | `async with anyenv.http_session(...) as s:` |

The body helpers (`get_json`, `get_text`, `post_json`, ...) and their `*_sync` versions
keep their API.

## JSON and TOML

`load_json` / `dump_json` and `load_toml` / `dump_toml` use the fastest installed backend
(JSON: meteorjson from `anyenv[orjson]`, then pydantic-core, msgspec, the stdlib; TOML:
toml-rs, rtoml, then the stdlib `tomllib` with `tomli-w`). Pass `return_type` to validate
the result against a type (pydantic models, dataclasses, `TypedDict`, ...):

```python
import dataclasses

import anyenv


@dataclasses.dataclass
class Config:
    name: str
    port: int


anyenv.load_json('{"name": "app", "port": 8080}')  # {'name': 'app', 'port': 8080}
anyenv.load_json('{"name": "app", "port": 8080}', return_type=Config)  # Config(...)
anyenv.dump_json({"b": 1, "a": 2}, indent=True, sort_keys=True)  # str
anyenv.load_toml('[tool]\nname = "app"')  # {'tool': {'name': 'app'}}
anyenv.dump_toml({"tool": {"name": "app"}})  # '[tool]\nname = "app"\n'
```

Parse errors raise `JsonLoadError` / `TomlLoadError`, a failed validation a `TypeError`.
`backend="stdlib"` (or `"orjson"`, `"pydantic"`, `"msgspec"`) picks a JSON backend
explicitly.

## LSP diagnostics

`anyenv.lsp_servers.DiagnosticRunner` runs the CLI diagnostics of language servers
(pyright, mypy, ty, ...): `register_defaults()` registers the known ones, `run(server_id,
files)` runs one, `run_all(files, concurrency=n)` runs up to `n` servers at once (default:
one after another).

## Package Installation

Programmatically install Python packages across environments:

```python
from anyenv import install, install_sync

await install("requests")  # pip in CPython, micropip in Pyodide
await install("requests", version="2.32.0")
await install("requests", upgrade=True)
install_sync("matplotlib")  # synchronous version
```

## Async Utilities

Utilities for running async/sync code and managing concurrency:

```python
from anyenv import call_and_gather, gather, run_in_thread, run_sync

# Run a coroutine from sync code (from inside a running loop: in a new thread)
result = run_sync(async_function())

# Run a blocking function in a worker thread from async code
result = await run_in_thread(sync_function, arg1, arg2)

# Like asyncio.gather: the first failure is raised as itself, not as an ExceptionGroup
results = await gather(async_func1(), async_func2(), return_exceptions=True)

# Call several async callables with the same (or per-callable) arguments
results = await call_and_gather([handler1, handler2], args=(event,), limit=5)
```

## Threading and Concurrency

Manage concurrent operations with ThreadGroup and spawners:

```python
from anyenv import ThreadGroup, function_spawner, method_spawner

# Run functions in threads; leaving the block waits for all of them
async with ThreadGroup(max_workers=4) as group:  # also `with ThreadGroup() ...`
    group.spawn(some_function, arg1, arg2)
    group.spawn(another_function, arg3)
print(group.results)  # in spawn order


# Decorators: an async function that can also run synchronously or in the background
@function_spawner
async def fetch(url: str) -> str: ...


text = fetch.sync("https://example.com")  # from sync code
task = fetch.submit("https://example.com")  # in a running loop: fire and forget


class Client:
    @method_spawner
    async def load(self, key: str) -> bytes: ...
```

## Environment Compatibility

All functionality automatically adapts to the execution environment:

- **PyOdide**: Uses browser-compatible implementations (HTTP through `fetch`)
- **Standard Python**: HTTP through httpx2 (or legacy httpx)
- **Limited environments**: Falls back to stdlib implementations
- **Async contexts**: Provides async implementations
- **Sync contexts**: Provides synchronous alternatives

This ensures your code works consistently across web browsers, Jupyter notebooks, serverless functions, and traditional Python environments.
