"""Regression tests for the HTTP response cache of the httpx backends.

All requests go to a local test server which counts how often each path was hit.
"""

from collections import Counter
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import stat
import sys
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

import anyenv
from anyenv.http.httpx_backend.cache import CACHE_DB_NAME


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


BODY = b'{"answer": 42}'
HITS: Counter[str] = Counter()
_LOCK = threading.Lock()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        with _LOCK:
            HITS[self.path] += 1
        body = BODY
        if path == "/echo":
            body = f"{self.headers.get('Authorization')} {self.headers.get('X-API-Key')}".encode()
        if path.startswith("/redirect/"):
            self.send_response(302)
            self.send_header("Location", self.path.removeprefix("/redirect"))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        # Like many APIs: tell clients not to cache. anyenv caches anyway.
        self.send_header("Cache-Control", "max-age=0")
        if path == "/gzip":
            body = gzip.compress(BODY)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def server_url() -> Iterator[str]:
    """Serve the counting handler on a random local port."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture
def url(server_url: str, request: pytest.FixtureRequest) -> str:
    """A URL unique to the running test, so hit counts don't leak between tests."""
    name = "".join(c if c.isalnum() else "_" for c in request.node.name)
    return f"{server_url}/gzip?test={name}"


def _hits(url: str) -> int:
    parts = urlsplit(url)
    return HITS[f"{parts.path}?{parts.query}"]


def _shift_time(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    real_time = time.time
    monkeypatch.setattr(time, "time", lambda: real_time() + seconds)


def test_cache_settings_parse_ttl_and_dir(tmp_path: Path) -> None:
    """Cache settings take a directory and a TTL given as a period."""
    from anyenv.http.session import CacheSettings

    settings = CacheSettings.create(True, tmp_path, "1w")
    assert settings.directory == tmp_path
    assert settings.ttl == 7 * 24 * 3600
    assert CacheSettings.create(True).ttl == 3600  # noqa: PLR2004
    # Zero seconds is a TTL, not a request for the default.
    assert CacheSettings.create(True, cache_ttl=0).ttl == 0
    assert CacheSettings.create(True, cache_ttl="0s").ttl == 0


async def test_repeated_requests_hit_cache(httpx_flavour: str, url: str, tmp_path: Path) -> None:
    """Repeated requests hit cache."""
    for _ in range(4):
        data = await anyenv.get_bytes(url, cache=True, cache_ttl="1w", cache_dir=tmp_path)
        assert data == BODY
    assert _hits(url) == 1
    assert (tmp_path / CACHE_DB_NAME).exists()


def test_repeated_sync_requests_hit_cache(httpx_flavour: str, url: str, tmp_path: Path) -> None:
    """Repeated sync requests hit cache."""
    for _ in range(4):
        data = anyenv.get_json_sync(url, cache=True, cache_ttl="1w", cache_dir=tmp_path)
        assert data == {"answer": 42}
    assert _hits(url) == 1


async def test_sync_requests_inside_event_loop_hit_cache(url: str, tmp_path: Path) -> None:
    """Sync requests inside event loop hit cache."""
    # run_sync falls back to a worker thread when a loop is already running.
    for _ in range(3):
        assert anyenv.get_bytes_sync(url, cache=True, cache_dir=tmp_path) == BODY
    assert _hits(url) == 1


async def test_default_backend_uses_given_cache_dir(url: str, tmp_path: Path) -> None:
    """Default backend uses given cache dir."""
    await anyenv.get_bytes(url, cache=True, cache_dir=tmp_path)
    await anyenv.get_bytes(url, cache=True, cache_dir=tmp_path)
    assert (tmp_path / CACHE_DB_NAME).exists()
    assert _hits(url) == 1


async def test_cache_false_always_fetches(url: str, tmp_path: Path) -> None:
    """Cache false always fetches."""
    await anyenv.get_bytes(url, cache=True, cache_dir=tmp_path)
    await anyenv.get_bytes(url, cache=False, cache_dir=tmp_path)
    assert _hits(url) == 2  # noqa: PLR2004


async def test_cache_ttl_is_honored(
    httpx_flavour: str, url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cache ttl is honored."""
    opts = {"cache": True, "cache_dir": tmp_path}
    await anyenv.get_bytes(url, cache_ttl="1w", **opts)  # type: ignore[arg-type]
    # Past the old hard-coded 1h default, but within the requested week.
    _shift_time(monkeypatch, 2 * 3600)
    await anyenv.get_bytes(url, cache_ttl="1w", **opts)  # type: ignore[arg-type]
    assert _hits(url) == 1
    # A caller with a shorter TTL treats the 2h old entry as stale.
    await anyenv.get_bytes(url, cache_ttl="1h", **opts)  # type: ignore[arg-type]
    assert _hits(url) == 2  # noqa: PLR2004


async def test_entry_expires_after_ttl(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entry expires after ttl."""
    await anyenv.get_bytes(url, cache=True, cache_ttl=60, cache_dir=tmp_path)
    _shift_time(monkeypatch, 120)
    assert await anyenv.get_bytes(url, cache=True, cache_ttl=60, cache_dir=tmp_path) == BODY
    assert _hits(url) == 2  # noqa: PLR2004


async def _stored_entries(tmp_path: Path, url: str) -> list[tuple[dict[str, str], bytes]]:
    import hishel

    from anyenv.http.httpx_backend.cache import cache_key

    storage = hishel.AsyncSqliteStorage(database_path=str(tmp_path / CACHE_DB_NAME))
    try:
        result = []
        for entry in await storage.get_entries(cache_key("GET", url)):
            body = b"".join([chunk async for chunk in entry.response.stream])  # type: ignore[union-attr]
            result.append((dict(entry.response.headers), body))
        return result
    finally:
        await storage.close()


async def test_bodies_are_stored_decoded(httpx_flavour: str, url: str, tmp_path: Path) -> None:
    """Bodies are stored decoded."""
    await anyenv.get_bytes(url, cache=True, cache_dir=tmp_path)
    [(headers, body)] = await _stored_entries(tmp_path, url)
    assert body == BODY
    assert "content-encoding" not in {k.lower() for k in headers}


async def _store_legacy_entry(tmp_path: Path, url: str, encoding: str, body: bytes) -> None:
    """Write an entry like hishel does without anyenv's decoding layer."""
    import hishel

    from anyenv.http.httpx_backend.cache import cache_key

    storage = hishel.AsyncSqliteStorage(database_path=str(tmp_path / CACHE_DB_NAME))
    try:
        request = hishel.Request(method="GET", url=url, headers=hishel.Headers({}))

        async def stream() -> object:
            yield body

        response = hishel.Response(
            status_code=200,
            headers=hishel.Headers({"content-encoding": encoding}),
            stream=stream(),  # type: ignore[arg-type]
        )
        entry = await storage.create_entry(request, response, cache_key("GET", url))
        async for _ in entry.response.stream:  # type: ignore[union-attr]
            pass  # the entry is committed once its stream was read
    finally:
        await storage.close()
    assert len(await _stored_entries(tmp_path, url)) == 1


async def test_entry_with_unsupported_encoding_is_refetched(
    httpx_flavour: str, url: str, tmp_path: Path
) -> None:
    """Entry with unsupported encoding is refetched."""
    # E.g. stored zstd-encoded by an environment that supports zstd.
    await _store_legacy_entry(tmp_path, url, "x-unsupported", b"\x28\xb5\x2f\xfd garbage")
    data = await anyenv.get_json(url, cache=True, cache_dir=tmp_path)
    assert data == {"answer": 42}
    assert _hits(url) == 1
    # The refetched entry replaced the broken one and is served from now on.
    assert await anyenv.get_json(url, cache=True, cache_dir=tmp_path) == data
    assert _hits(url) == 1


async def test_corrupt_entry_is_refetched(httpx_flavour: str, url: str, tmp_path: Path) -> None:
    """Corrupt entry is refetched."""
    await _store_legacy_entry(tmp_path, url, "gzip", b"definitely not gzip")
    data = await anyenv.get_bytes(url, cache=True, cache_dir=tmp_path)
    assert data == BODY
    assert _hits(url) == 1


async def test_legacy_decodable_entry_is_served(url: str, tmp_path: Path) -> None:
    """Legacy decodable entry is served."""
    await _store_legacy_entry(tmp_path, url, "gzip", gzip.compress(BODY))
    assert await anyenv.get_bytes(url, cache=True, cache_dir=tmp_path) == BODY
    assert _hits(url) == 0


def test_corrupt_database_is_a_cache_miss(url: str, tmp_path: Path) -> None:
    """Corrupt database is a cache miss."""
    (tmp_path / CACHE_DB_NAME).write_bytes(b"this is not a sqlite database" * 100)
    assert anyenv.get_bytes_sync(url, cache=True, cache_dir=tmp_path) == BODY
    assert _hits(url) == 1


async def test_session_requests_hit_cache(
    httpx_flavour: str, server_url: str, tmp_path: Path
) -> None:
    """Session requests hit cache, also those of the module helpers inside it."""
    path = f"/gzip?test=session_{httpx_flavour}"
    async with anyenv.http_session(
        base_url=server_url, cache=True, cache_dir=tmp_path, cache_ttl="1d"
    ) as session:
        for _ in range(3):
            response = await session.get(path)
            assert response.content == BODY
        assert await anyenv.get_bytes(path) == BODY
    assert HITS[path] == 1


async def test_memory_cache_backend(
    server_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cache_backend="memory" caches for the session's lifetime only, in memory."""
    monkeypatch.chdir(tmp_path)
    path = "/gzip?test=memory"
    for _ in range(2):
        async with anyenv.http_session(
            base_url=server_url, cache=True, cache_backend="memory"
        ) as session:
            await session.get(path)
            await session.get(path)
    assert HITS[path] == 2  # noqa: PLR2004
    assert list(tmp_path.iterdir()) == []


async def test_other_options_come_from_the_session(url: str, tmp_path: Path) -> None:
    """A call with only another TTL still caches, in the session's directory."""
    async with anyenv.http_session(cache=True, cache_dir=tmp_path):
        for _ in range(3):
            assert await anyenv.get_bytes(url, cache_ttl="1d") == BODY
        assert _hits(url) == 1
        assert await anyenv.get_bytes(url) == BODY  # the same database
    assert _hits(url) == 1


async def test_cache_dir_inside_a_memory_session(url: str, tmp_path: Path) -> None:
    """A call that names a directory caches there, also if the session caches in memory."""
    async with anyenv.http_session(cache=True, cache_backend="memory"):
        for _ in range(2):
            await anyenv.get_bytes(url, cache_dir=tmp_path)
    assert _hits(url) == 1
    assert (tmp_path / CACHE_DB_NAME).exists()


@pytest.mark.parametrize("hops", [1, 2])
@pytest.mark.parametrize("path", ["/plain", "/gzip"])
async def test_cached_response_keeps_its_final_url(
    httpx_flavour: str, server_url: str, tmp_path: Path, path: str, hops: int
) -> None:
    """After redirects, a cached response has the same URL as the first one."""
    query = f"?test={httpx_flavour}{hops}&q=a%20b"
    url = f"{server_url}{'/redirect' * hops}{path}{query}"
    for _ in range(3):
        response = await anyenv.get(url, cache=True, cache_dir=tmp_path)
        assert response.url == f"{server_url}{path}{query}"
        assert response.content == BODY
    assert _hits(url) == _hits(f"{server_url}{path}{query}") == 1
    # The target has an entry of its own.
    response = await anyenv.get(f"{server_url}{path}{query}", cache=True, cache_dir=tmp_path)
    assert "x-anyenv-url" not in response.headers


async def test_cached_final_url_has_no_signature(server_url: str, tmp_path: Path) -> None:
    """A signature is for one request, so it is not stored."""
    query = "?test=signed&X-Amz-Date=1&sig=abc&key_id=2&page=3&monkey=4"
    for expected in (query, "?test=signed&key_id=2&page=3&monkey=4"):
        url = f"{server_url}/redirect/plain{query}"
        response = await anyenv.get(url, cache=True, cache_dir=tmp_path)
        assert response.url == f"{server_url}/plain{expected}"


@pytest.mark.parametrize("auth_type", ["bearer", "header"])
async def test_cache_is_keyed_by_credentials(
    httpx_flavour: str, auth_type: str, server_url: str, tmp_path: Path
) -> None:
    """One API key's cached response is never served for another."""
    url = f"{server_url}/echo?test={httpx_flavour}_{auth_type}"

    async def get(key: str) -> str:
        return await anyenv.get_text(
            url,
            cache=True,
            cache_dir=tmp_path,
            api_key=key,
            auth_type=auth_type,  # type: ignore[arg-type]
        )

    alice, bob = await get("alice"), await get("bob")
    assert "alice" in alice
    assert "bob" in bob
    assert await get("alice") == alice
    assert _hits(url) == 2  # noqa: PLR2004


@pytest.mark.parametrize(
    "options",
    [
        {"auth_type": "basic", "auth_username": "me"},
        {"auth_type": "query"},
        {"auth_type": "header", "auth_header_name": "X-Other"},
        "userinfo",
        "cookie",
    ],
    ids=str,
)
async def test_cache_is_keyed_by_other_credentials(
    options: dict[str, Any] | str, server_url: str, tmp_path: Path
) -> None:
    """Whatever carries them, each has an entry of its own."""
    url = f"{server_url}/echo?test=keyed_{str(options)[-12:-2]}"
    HITS.clear()
    for _ in range(2):
        for key in ("alice", "bob"):
            target, kwargs = url, {}
            if options == "userinfo":
                target = url.replace("//", f"//me:{key}@")
            elif options == "cookie":
                kwargs = {"headers": {"Cookie": key}}
            else:
                assert isinstance(options, dict)
                kwargs = {"api_key": key, **options}
            await anyenv.get(target, cache=True, cache_dir=tmp_path, **kwargs)
    assert sum(HITS.values()) == 2  # noqa: PLR2004


async def test_requests_are_not_stored(httpx_flavour: str, server_url: str, tmp_path: Path) -> None:
    """Only the method: the URL and the headers are part of the key, which is a hash."""
    folder = tmp_path / "cache"
    query = f"?test={httpx_flavour}_not_stored"
    calls: list[tuple[str, dict[str, Any]]] = [
        (f"{server_url}/plain{query}", {"api_key": "value-1"}),
        (f"{server_url}/plain{query}", {"api_key": "value-2", "auth_type": "header"}),
        (f"{server_url}/plain{query}", {"api_key": "value-3", "auth_type": "query"}),
        (f"{server_url.replace('//', '//me:value-4@')}/plain{query}", {}),
        (f"{server_url}/plain{query}", {"headers": {"Cookie": "value-5", "X-Other": "value-6"}}),
    ]
    for _ in range(2):
        for url, options in calls:
            assert await anyenv.get_bytes(url, cache=True, cache_dir=folder, **options) == BODY
    assert sum(count for path, count in HITS.items() if query in path) == len(calls)

    files = [file for file in folder.iterdir() if file.name.startswith(CACHE_DB_NAME)]
    assert files
    stored = b"".join(file.read_bytes() for file in files)
    assert BODY in stored
    assert b"value-" not in stored
    assert query.encode() not in stored
    if sys.platform != "win32":
        assert stat.filemode(folder.stat().st_mode) == "drwx------"
        assert {stat.filemode(file.stat().st_mode) for file in files} == {"-rw-------"}


async def test_redirected_requests_are_not_stored(
    httpx_flavour: str, server_url: str, tmp_path: Path
) -> None:
    """Of the URL after a redirect, only what doesn't sign it is stored."""
    query = f"?test={httpx_flavour}_redirected"
    url = f"{server_url}/redirect/redirect/plain{query}"
    calls: list[tuple[str, dict[str, Any]]] = [
        (url, {"api_key": "value-1", "auth_type": "query"}),
        (url.replace("//", "//me:value-2@", 1), {}),
        (url, {"headers": {"Cookie": "value-3", "X-Other": "value-4"}}),
        (f"{url}&access_token=value-5", {}),
    ]
    for _ in range(2):
        for target, options in calls:
            response = await anyenv.get(target, cache=True, cache_dir=tmp_path, **options)
            assert response.content == BODY
    hits = {path: count for path, count in HITS.items() if query in path}
    assert sum(count for path, count in hits.items() if path.startswith("/plain")) == len(calls)
    stored = b"".join(
        file.read_bytes() for file in tmp_path.iterdir() if file.name.startswith(CACHE_DB_NAME)
    )
    assert BODY in stored
    assert b"value-" not in stored
    assert b"/redirect/" not in stored


async def test_files_of_older_versions(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They are deleted, and an existing file becomes private."""
    import appdirs  # type: ignore[import-untyped]

    old = ["anyenv_cache.db", "anyenv_cache_hishel2.db", "anyenv_cache_hishel2.db-wal"]
    other = ["http_cache.db", "x_anyenv_cache.db"]
    for name in (*old, *other):
        (tmp_path / name).write_text("old")
    (tmp_path / CACHE_DB_NAME).touch(mode=0o644)
    assert await anyenv.get_bytes(url, cache=True, cache_dir=tmp_path) == BODY
    names = {file.name for file in tmp_path.iterdir()}
    assert names >= {CACHE_DB_NAME, *other}
    assert not names.intersection(old)
    if sys.platform != "win32":
        assert stat.filemode((tmp_path / CACHE_DB_NAME).stat().st_mode) == "-rw-------"
    # Another old name, which is not only ours
    monkeypatch.setattr(appdirs, "user_cache_dir", lambda *_: str(tmp_path))
    assert await anyenv.get_bytes(url, cache=True) == BODY
    assert not (tmp_path / "http_cache.db").exists()
    assert _hits(url) == 1
