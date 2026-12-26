"""Tests for the HTTP helpers and sessions against a local server."""

import asyncio
import contextlib
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

import anyenv
from anyenv.http.base import open_download_target
from anyenv.http.exceptions import RequestError, ResponseError


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


PAYLOAD = b"x" * 10_000


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.connections = 0
        self.requests: list[dict[str, str]] = []
        self.lock = threading.Lock()
        self.release_hang = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive: lets a client reuse a connection
    server: _Server

    def setup(self) -> None:
        super().setup()
        with self.server.lock:
            self.server.connections += 1

    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: bytes, content_type: str = "text/plain") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        with self.server.lock:
            self.server.requests.append({"path": self.path, **dict(self.headers)})
        match self.path.split("?")[0]:
            case "/json":
                self._send(200, json.dumps({"ok": True}).encode(), "application/json")
            case "/text":
                self._send(200, "grüße".encode(), "text/plain; charset=utf-8")
            case "/headers":
                self._send(200, json.dumps(dict(self.headers)).encode(), "application/json")
            case "/header-list":  # keeps repeated names
                self._send(200, json.dumps(self.headers.items()).encode(), "application/json")
            case "/response-headers":
                self.send_response(200)
                self.send_header("X-Title", "Hello")
                self.send_header("X-Multi", "first")
                self.send_header("X-Multi", "second")
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")
            case "/file":
                self._send(200, PAYLOAD, "application/octet-stream")
            case "/compressed":
                body = gzip.compress(PAYLOAD)
                self.send_response(200)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            case "/truncated":
                # Promises more than it sends, then closes the connection.
                self.send_response(200)
                self.send_header("Content-Length", str(len(PAYLOAD) * 2))
                self.end_headers()
                self.wfile.write(PAYLOAD)
                self.wfile.flush()
                self.close_connection = True
            case "/redirect":
                self.send_response(302)
                self.send_header("Location", "/json")
                self.send_header("Content-Length", "0")
                self.end_headers()
            case "/redirect-to":
                # Location from the query: /redirect-to?<absolute url>
                self.send_response(302)
                self.send_header("Location", self.path.split("?", 1)[1])
                self.send_header("Content-Length", "0")
                self.end_headers()
            case "/hang":
                # Accepts the request and never answers until teardown.
                self.server.release_hang.wait(timeout=10.0)
                self.close_connection = True
            case _:
                self._send(404, b"not found")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self._send(200, self.rfile.read(length), "application/json")


@pytest.fixture
def server() -> Iterator[_Server]:
    """A local server counting its connections."""
    srv = _Server()
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield srv
    srv.release_hang.set()
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def server_url(server: _Server) -> str:
    """Server url."""
    return f"http://127.0.0.1:{server.server_address[1]}"


# Helpers (no session: a client per call)


async def test_get_json(server_url: str, httpx_flavour: str) -> None:
    """Get json."""
    assert await anyenv.get_json(f"{server_url}/json") == {"ok": True}


async def test_get_text_and_bytes(server_url: str) -> None:
    """Get text and bytes."""
    assert await anyenv.get_text(f"{server_url}/text") == "grüße"
    assert await anyenv.get_bytes(f"{server_url}/file") == PAYLOAD


async def test_get_json_validates_return_type(server_url: str) -> None:
    """Get json validates return type."""
    from typing import TypedDict

    class Ok(TypedDict):
        ok: bool

    assert await anyenv.get_json(f"{server_url}/json", return_type=Ok) == {"ok": True}
    with pytest.raises(TypeError):
        await anyenv.get_json(f"{server_url}/json", return_type=list)


async def test_response_accessors_are_sync(server_url: str, httpx_flavour: str) -> None:
    """Response accessors are sync."""
    response = await anyenv.get(f"{server_url}/text")
    assert response.status_code == 200  # noqa: PLR2004
    assert response.reason == "OK"
    assert response.url == f"{server_url}/text"
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.text == "grüße"
    assert response.content == "grüße".encode()
    response = await anyenv.get(f"{server_url}/json")
    assert response.json() == {"ok": True}
    assert response.validated_json(dict) == {"ok": True}


async def test_response_headers(server_url: str, httpx_flavour: str) -> None:
    """Response headers are case-insensitive, read-only, and preserve lower-case iteration."""
    from collections.abc import Mapping

    response = await anyenv.get(f"{server_url}/response-headers")
    headers = response.headers
    assert isinstance(headers, Mapping)

    # Mixed-case lookup
    assert headers["X-Title"] == "Hello"
    assert headers["x-title"] == "Hello"
    assert headers["X-TITLE"] == "Hello"
    assert headers["Content-Type"] == "text/plain"
    with pytest.raises(KeyError):
        _ = headers["X-Missing"]

    # Repeated headers stay joined by commas
    assert headers["X-Multi"] == "first, second"
    assert headers["x-multi"] == "first, second"

    # Membership ('in')
    assert "X-Title" in headers
    assert "x-title" in headers
    assert "X-TITLE" in headers
    assert "X-Missing" not in headers
    assert None not in headers  # type: ignore[operator]

    # .get()
    assert headers.get("X-Title") == "Hello"
    assert headers.get("x-title") == "Hello"
    assert headers.get("X-TITLE") == "Hello"
    assert headers.get("X-Missing") is None
    assert headers.get("X-Missing", "fallback") == "fallback"

    # Iteration yields lower-case names in order
    names = list(headers)
    assert len(headers) == len(names)
    assert all(name == name.lower() for name in names)
    assert names.index("x-title") < names.index("x-multi") < names.index("content-type")

    # Read-only
    with pytest.raises(TypeError):
        headers["X-Title"] = "changed"  # type: ignore[index]


async def test_follows_redirects(server_url: str, httpx_flavour: str) -> None:
    """Follows redirects."""
    assert await anyenv.get_json(f"{server_url}/redirect") == {"ok": True}


async def test_post_json(server_url: str, httpx_flavour: str) -> None:
    """Post json."""
    response = await anyenv.post(f"{server_url}/echo", json={"a": 1})
    assert response.json() == {"a": 1}
    assert await anyenv.post_json(f"{server_url}/echo", {"b": 2}) == {"b": 2}


async def test_http_error(server_url: str, httpx_flavour: str) -> None:
    """Http error."""
    with pytest.raises(ResponseError) as info:
        await anyenv.get(f"{server_url}/missing")
    assert info.value.status_code == 404  # noqa: PLR2004
    assert info.value.response is not None
    assert info.value.response.text == "not found"


async def test_connection_error(httpx_flavour: str) -> None:
    """Connection error."""
    with pytest.raises(RequestError):
        await anyenv.get("http://127.0.0.1:1/", timeout=2)


async def test_timeout_raises_request_error(httpx_flavour: str) -> None:
    """Timeout raises request error."""
    import socket

    # A listening socket which never accepts or answers.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(0)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        with pytest.raises(RequestError):
            await anyenv.get(url, timeout=0.5)


def test_default_timeout_configuration(httpx_flavour: str) -> None:
    """Default client timeout is DEFAULT_TIMEOUT (30 s) with a 10 s connect limit."""
    from anyenv.http.session import DEFAULT_TIMEOUT, CacheSettings, create_client

    assert DEFAULT_TIMEOUT == 30.0  # noqa: PLR2004
    client, mod = create_client(CacheSettings.create(False))
    assert isinstance(client.timeout, mod.Timeout)
    assert client.timeout.connect == 10.0  # noqa: PLR2004
    assert client.timeout.read == 30.0  # noqa: PLR2004
    assert client.timeout.write == 30.0  # noqa: PLR2004
    assert client.timeout.pool == 30.0  # noqa: PLR2004


async def test_default_timeout_applies_and_none_disables(
    server_url: str, httpx_flavour: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hanging server times out after DEFAULT_TIMEOUT; timeout=None waits past it."""
    import time

    from anyenv.http import session as session_mod

    monkeypatch.setattr(session_mod, "DEFAULT_TIMEOUT", 0.3)

    start = time.monotonic()
    with pytest.raises(RequestError):
        await anyenv.get(f"{server_url}/hang")
    elapsed = time.monotonic() - start
    assert elapsed < 2.0  # noqa: PLR2004

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anyenv.get(f"{server_url}/hang", timeout=None), timeout=0.6)


async def test_session_timeout_and_per_call_override(
    server_url: str, httpx_flavour: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Session timeout applies to helpers inside it; per-call timeout overrides it."""
    from anyenv.http import session as session_mod

    monkeypatch.setattr(session_mod, "DEFAULT_TIMEOUT", 0.25)

    # Default http_session() uses DEFAULT_TIMEOUT for helpers inside it.
    async with anyenv.http_session():
        with pytest.raises(RequestError):
            await anyenv.get(f"{server_url}/hang")

    # Explicit session timeout applies to helpers; per-call number and None override it.
    async with anyenv.http_session(timeout=0.25):
        with pytest.raises(RequestError):
            await anyenv.get(f"{server_url}/hang")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anyenv.get(f"{server_url}/hang", timeout=5.0), timeout=0.5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anyenv.get(f"{server_url}/hang", timeout=None), timeout=0.5)

    # Session with timeout=None waits past DEFAULT_TIMEOUT; per-call number overrides it.
    async with anyenv.http_session(timeout=None):
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anyenv.get(f"{server_url}/hang"), timeout=0.5)
        with pytest.raises(RequestError):
            await anyenv.get(f"{server_url}/hang", timeout=0.25)


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"api_key": "k"}, {"Authorization": "Bearer k"}),
        (
            {"api_key": "k", "auth_type": "basic", "auth_username": "u"},
            {"Authorization": "Basic dTpr"},
        ),
        ({"api_key": "k", "auth_type": "header"}, {"X-API-Key": "k"}),
        ({"api_key": "k", "auth_type": "header", "auth_header_name": "X-T"}, {"X-T": "k"}),
    ],
)
async def test_auth_headers(
    server_url: str, options: dict[str, Any], expected: dict[str, str]
) -> None:
    """Auth headers."""
    sent = await anyenv.get_json(f"{server_url}/headers", **options)
    assert {k: sent[k] for k in expected} == expected


@pytest.mark.parametrize("value", ["abc123\n", "abc123 ", "abc\r\n123", "abc123\0"])
@pytest.mark.parametrize("auth_type", ["bearer", "header", None])
async def test_header_value_that_cannot_be_sent(
    server_url: str, tmp_path: Path, value: str, auth_type: Any
) -> None:
    """The error names the header, not the value."""
    name = "Authorization" if auth_type == "bearer" else "X-API-Key"
    options: dict[str, Any] = {"api_key": value, "auth_type": auth_type}
    if auth_type is None:
        options = {"headers": {name: value}}
        with pytest.raises(RequestError, match=f"header '{name}'"):
            await anyenv.download(server_url, tmp_path / "file", headers={name: value})
    with pytest.raises(RequestError, match=f"header '{name}'") as exc_info:
        await anyenv.get(server_url, **options)
    assert "123" not in str(exc_info.value)
    assert exc_info.value.__cause__ is exc_info.value.__context__ is None


async def test_query_auth(server: _Server, server_url: str) -> None:
    """Query auth."""
    await anyenv.get(f"{server_url}/json", api_key="k", auth_type="query", params={"a": 1})
    assert server.requests[-1]["path"] == "/json?a=1&api_key=k"


@pytest.mark.parametrize(
    ("url", "options", "path"),
    [
        ("/json?q=a%20b&page=2", {}, "/json?q=a%20b&page=2"),
        ("/json?q=a%20b&page=2", {"params": {}}, "/json?q=a%20b&page=2"),
        ("/json?q=a&page=2", {"params": {"limit": 5}}, "/json?q=a&page=2&limit=5"),
        ("/json?q=a&page=2", {"params": {"page": 3}}, "/json?q=a&page=3"),
        ("/json?q=a&q=b", {"params": {"x": ["1", "2"]}}, "/json?q=a&q=b&x=1&x=2"),
        ("/json?q=a", {"api_key": "k", "auth_type": "query"}, "/json?q=a&api_key=k"),
        ("/json?q=a#top", {"params": {"b": 1}}, "/json?q=a&b=1"),
    ],
)
async def test_parameters_are_added_to_the_query(
    server: _Server,
    server_url: str,
    httpx_flavour: str,
    url: str,
    options: dict[str, Any],
    path: str,
) -> None:
    """The query of the URL is kept."""
    await anyenv.get(f"{server_url}{url}", **options)
    async with anyenv.http_session(base_url=server_url) as session:
        await session.get(url, **options)
    assert [request["path"] for request in server.requests] == [path, path]


@pytest.mark.parametrize("url", ["http://localhost:99999/", "http://[::1/", "http://a\nb/"])
async def test_invalid_url_is_a_request_error(httpx_flavour: str, tmp_path: Path, url: str) -> None:
    """Like all other failed requests."""
    with pytest.raises(RequestError, match="Invalid URL: "):
        await anyenv.get(url)
    with pytest.raises(RequestError, match="Invalid URL: "):
        await anyenv.download(url, tmp_path / "file")


async def test_timeout_has_a_message(server_url: str, httpx_flavour: str, tmp_path: Path) -> None:
    """The text of httpx's timeouts is empty."""
    with pytest.raises(RequestError, match="Request failed: ReadTimeout"):
        await anyenv.get(f"{server_url}/hang", timeout=0.05)
    with pytest.raises(RequestError, match="Download failed: ReadTimeout"):
        await anyenv.download(f"{server_url}/hang", tmp_path / "file", timeout=0.05)


async def test_download(server_url: str, httpx_flavour: str, tmp_path: Path) -> None:
    """Streaming download writes file and reports progress (sync and async callbacks)."""
    target = tmp_path / "file.bin"
    progress: list[tuple[int, int]] = []

    async def on_progress(cur: int, total: int) -> None:
        progress.append((cur, total))

    await anyenv.download(f"{server_url}/file", target, progress_callback=on_progress)
    assert target.read_bytes() == PAYLOAD
    assert progress[-1] == (len(PAYLOAD), len(PAYLOAD))
    target.unlink()
    anyenv.download_sync(f"{server_url}/file", target, progress_callback=lambda c, t: None)
    assert target.read_bytes() == PAYLOAD


async def test_progress_of_a_compressed_download(
    server_url: str, httpx_flavour: str, tmp_path: Path
) -> None:
    """Both numbers are sizes as sent."""
    target = tmp_path / "file.bin"
    progress: list[tuple[int, int]] = []
    await anyenv.download(
        f"{server_url}/compressed", target, progress_callback=lambda *args: progress.append(args)
    )
    assert target.read_bytes() == PAYLOAD
    size = len(gzip.compress(PAYLOAD))
    assert progress[-1] == (size, size)


def test_downloads_to_the_same_path_do_not_mix(tmp_path: Path) -> None:
    """Each one writes a file of its own; the last one to finish wins."""
    target = tmp_path / ("ä" * 120 + ".bin")
    with open_download_target(target) as first:
        first.write(b"fir")
        with open_download_target(target) as second:
            second.write(b"second")
        assert target.read_bytes() == b"second"
        with contextlib.suppress(ValueError), open_download_target(target) as third:
            third.write(b"third")
            raise ValueError("broken")
        assert target.read_bytes() == b"second"
        first.write(b"st")
    assert target.read_bytes() == b"first"
    assert [p.name for p in tmp_path.iterdir()] == [target.name]


async def test_download_http_error_has_body(server_url: str, tmp_path: Path) -> None:
    """Download http error has body."""
    with pytest.raises(ResponseError) as info:
        await anyenv.download(f"{server_url}/missing", tmp_path / "x")
    assert info.value.response is not None
    assert info.value.response.text == "not found"
    assert list(tmp_path.iterdir()) == []


async def test_failed_download_leaves_target_alone(
    server_url: str, httpx_flavour: str, tmp_path: Path
) -> None:
    """A download cut short neither leaves a partial file nor clobbers the old one."""
    target = tmp_path / "file.bin"
    target.write_bytes(b"old")
    with pytest.raises(RequestError):
        await anyenv.download(f"{server_url}/truncated", target)
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["file.bin"]


def test_sync_helpers(server_url: str) -> None:
    """Sync helpers."""
    assert anyenv.get_json_sync(f"{server_url}/json") == {"ok": True}
    assert anyenv.get_text_sync(f"{server_url}/text") == "grüße"
    assert anyenv.get_bytes_sync(f"{server_url}/file") == PAYLOAD
    assert anyenv.get_sync(f"{server_url}/json").json() == {"ok": True}
    assert anyenv.post_sync(f"{server_url}/e", json=[1]).json() == [1]
    assert anyenv.post_json_sync(f"{server_url}/e", {"a": 1}) == {"a": 1}
    assert anyenv.request_sync("GET", f"{server_url}/json").status_code == 200  # noqa: PLR2004


def test_sync_helpers_apply_header_middlewares(
    server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sync helpers apply header middlewares."""
    from anyenv.http.middleware import header_middlewares

    def middleware(url: str, headers: dict[str, str]) -> dict[str, str]:
        return {**headers, "X-Middleware": "yes"}

    header_middlewares.add(middleware)
    try:
        assert anyenv.get_json_sync(f"{server_url}/headers")["X-Middleware"] == "yes"
    finally:
        header_middlewares.remove(middleware)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/phil65/anyenv",
        "https://api.github.com/repos/phil65/anyenv",
        "https://API.GitHub.com:443/repos",
    ],
)
def test_github_token_goes_to_github(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """GH_TOKEN goes to github.com and api.github.com over https."""
    from anyenv.http.middleware import github_token_middleware

    monkeypatch.setenv("GH_TOKEN", "secret")
    assert github_token_middleware(url, {}) == {"Authorization": "Bearer secret"}


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/?next=github.com",
        "https://evil.example/github.com/x",
        "https://github.com.evil.example/",
        "https://notgithub.com/",
        "https://github.com@evil.example/",
        "http://api.github.com/repos",  # cleartext
        "/relative/github.com",
    ],
)
def test_github_token_stays_off_other_hosts(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A URL that merely mentions github.com doesn't get GH_TOKEN (was a substring match)."""
    from anyenv.http.middleware import github_token_middleware

    monkeypatch.setenv("GH_TOKEN", "secret")
    assert github_token_middleware(url, {}) == {}


def test_github_token_keeps_an_authorization_in_any_case(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller's own authorization header (any capitalisation) is not doubled."""
    from anyenv.http.middleware import github_token_middleware

    monkeypatch.setenv("GH_TOKEN", "secret")
    headers = {"authorization": "token mine"}
    assert github_token_middleware("https://api.github.com/user", headers) == headers


# Sessions


async def test_session_reuses_one_connection(
    server: _Server, server_url: str, httpx_flavour: str
) -> None:
    """N requests in a session go over one TCP connection; without one, N connections."""
    for _ in range(5):
        await anyenv.get_json(f"{server_url}/json")
    assert server.connections == 5  # noqa: PLR2004

    server.connections = 0
    async with anyenv.http_session() as session:
        for _ in range(3):
            assert await session.get_json(f"{server_url}/json") == {"ok": True}
        for _ in range(3):  # the module helpers pick up the open session
            assert await anyenv.get_json(f"{server_url}/json") == {"ok": True}
        await anyenv.post_json(f"{server_url}/echo", {"a": 1})
        assert await anyenv.get_text(f"{server_url}/text") == "grüße"
    assert server.connections == 1


async def test_session_base_url_and_headers(server: _Server, server_url: str) -> None:
    """Session base url and headers."""
    async with anyenv.http_session(base_url=server_url, headers={"X-Token": "secret"}) as s:
        sent = await s.get_json("/headers")
        assert sent["X-Token"] == "secret"
        sent = await anyenv.get_json("headers", headers={"X-Other": "1"})
        assert sent["X-Token"] == "secret"
        assert sent["X-Other"] == "1"
        # Absolute URLs elsewhere don't get the session's headers (no leaked tokens).
        other = server_url.replace("127.0.0.1", "localhost")
        sent = await anyenv.get_json(f"{other}/headers")
        assert "X-Token" not in sent


async def test_redirect_to_other_origin_drops_bound_headers(
    server_url: str, httpx_flavour: str
) -> None:
    """A redirect to another origin carries neither the base_url's headers nor the api key."""
    other = server_url.replace("127.0.0.1", "localhost")
    to_other = f"/redirect-to?{other}/headers"
    async with anyenv.http_session(base_url=server_url, headers={"X-Token": "secret"}) as s:
        sent = await s.get_json(to_other, headers={"X-Mine": "1"})
        assert "X-Token" not in sent
        assert sent["X-Mine"] == "1"  # the caller's own headers: as httpx does
        sent = await s.get_json(to_other, api_key="key", auth_type="header")
        assert "X-API-Key" not in sent
        assert "X-Token" not in sent
        # A redirect within the origin keeps them.
        sent = await s.get_json(
            f"/redirect-to?{server_url}/headers", api_key="key", auth_type="header"
        )
        assert sent["X-Token"] == "secret"
        assert sent["X-API-Key"] == "key"
    sent = await anyenv.get_json(
        f"{server_url}{to_other}", api_key="key", auth_type="header", auth_header_name="X-Key"
    )
    assert "X-Key" not in sent


async def test_download_redirect_to_other_origin_drops_bound_headers(
    server_url: str, tmp_path: Path
) -> None:
    """Downloads follow the same rule."""
    other = server_url.replace("127.0.0.1", "localhost")
    target = tmp_path / "headers.json"
    async with anyenv.http_session(base_url=server_url, headers={"X-Token": "secret"}) as s:
        await s.download(f"/redirect-to?{other}/headers", target)
    assert "X-Token" not in json.loads(target.read_text())


@pytest.mark.parametrize("path", ["/web/2024/https://example.com/", "/x?u=http://a", "/x#a://b"])
async def test_url_inside_of_a_relative_path(server_url: str, path: str) -> None:
    """As in the paths of web archives and proxies."""
    async with anyenv.http_session(base_url=server_url) as s:
        assert s.resolve(path) == f"{server_url}{path}"
        assert s.resolve(path.removeprefix("/")) == f"{server_url}{path}"
        assert s.resolve(f"HTTPS://example.com{path}") == f"HTTPS://example.com{path}"


async def test_session_headers_without_base_url_go_everywhere(server_url: str) -> None:
    """Session headers without base url go everywhere."""
    async with anyenv.http_session(headers={"X-Token": "t"}):
        assert (await anyenv.get_json(f"{server_url}/headers"))["X-Token"] == "t"


async def test_session_errors(server_url: str) -> None:
    """Session errors."""
    async with anyenv.http_session(base_url=server_url) as s:
        with pytest.raises(ResponseError):
            await s.get("/missing")
    async with anyenv.http_session(base_url="http://127.0.0.1:1") as s:
        with pytest.raises(RequestError):
            await s.get("/")


async def test_session_timeout(server_url: str) -> None:
    """Session timeout."""
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(0)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        async with anyenv.http_session(timeout=0.3):
            with pytest.raises(RequestError):
                await anyenv.get(url)


async def test_session_download(server_url: str, tmp_path: Path) -> None:
    """Session download."""
    async with anyenv.http_session(base_url=server_url) as s:
        await s.download("/file", tmp_path / "f")
        await anyenv.download("/file", tmp_path / "g")
    assert (tmp_path / "f").read_bytes() == (tmp_path / "g").read_bytes() == PAYLOAD


async def test_nested_sessions_innermost_wins(server_url: str) -> None:
    """Nested sessions innermost wins."""
    from anyenv.http.session import current_session

    assert current_session() is None
    async with anyenv.http_session(headers={"X-Level": "outer"}) as outer:
        assert current_session() is outer
        async with anyenv.http_session(headers={"X-Level": "inner"}) as inner:
            assert current_session() is inner
            assert (await anyenv.get_json(f"{server_url}/headers"))["X-Level"] == "inner"
        assert current_session() is outer
        assert (await anyenv.get_json(f"{server_url}/headers"))["X-Level"] == "outer"
    assert current_session() is None


async def test_session_scope_across_tasks(server_url: str) -> None:
    """Tasks started inside a session use it; a session in one task doesn't leak to others."""
    from anyenv.http.session import current_session

    seen: dict[str, object] = {}
    entered = asyncio.Event()
    release = asyncio.Event()

    async def other_task() -> None:
        await entered.wait()
        seen["sibling"] = current_session()
        release.set()

    async def with_session() -> None:
        async with anyenv.http_session() as s:
            seen["own"] = s

            async def child() -> object:
                return current_session()

            seen["child"] = await asyncio.create_task(child())
            entered.set()
            await release.wait()

    await asyncio.gather(other_task(), with_session())
    assert seen["child"] is seen["own"]
    assert seen["sibling"] is None


async def test_task_outliving_its_session_gets_own_client(server_url: str) -> None:
    """Task outliving its session gets own client."""
    from anyenv.http.session import current_session

    async with anyenv.http_session():
        go = asyncio.Event()

        async def late() -> Any:
            await go.wait()
            return current_session(), await anyenv.get_json(f"{server_url}/json")

        task = asyncio.create_task(late())
    go.set()
    session, data = await task
    assert session is None
    assert data == {"ok": True}


async def test_sync_helpers_inside_session_use_own_client(server: _Server, server_url: str) -> None:
    """A *_sync helper runs on another loop, where the session's client can't work."""
    async with anyenv.http_session() as session:
        await session.get(f"{server_url}/json")
        assert anyenv.get_json_sync(f"{server_url}/json") == {"ok": True}
    assert server.connections == 2  # noqa: PLR2004


async def test_session_with_other_cache_options_uses_own_client(
    server: _Server, server_url: str, tmp_path: Path
) -> None:
    """Session with other cache options uses own client."""
    async with anyenv.http_session() as session:
        await session.get(f"{server_url}/json")
        await anyenv.get(f"{server_url}/json")  # same options: the session
        await anyenv.get(f"{server_url}/json", cache=False)  # same: the session
        await anyenv.get(f"{server_url}/json", cache=True, cache_dir=tmp_path)  # own client
    assert server.connections == 2  # noqa: PLR2004


async def test_other_cache_options_keep_base_url_and_headers(
    server_url: str, httpx_flavour: str, tmp_path: Path
) -> None:
    """The own client of such a call is set up like the session, except for the cache."""
    async with anyenv.http_session(base_url=server_url, headers={"X-Token": "secret"}):
        for url in ("/headers", f"{server_url}/headers"):
            sent = await anyenv.get_json(url, cache=True, cache_dir=tmp_path)
            assert sent["X-Token"] == "secret"
        # As through the session itself, its headers don't leave the base_url.
        other = server_url.replace("127.0.0.1", "localhost")
        sent = await anyenv.get_json(f"{other}/headers", cache=True, cache_dir=tmp_path)
        assert "X-Token" not in sent


@pytest.mark.parametrize("session_name", ["authorization", "Authorization"])
async def test_header_names_are_case_insensitive(
    session_name: str, server_url: str, httpx_flavour: str
) -> None:
    """A request's header or API key replaces the session's header of the same name."""

    async def sent(**options: Any) -> list[str]:
        headers = await anyenv.get_json(f"{server_url}/header-list", **options)
        return [value for name, value in headers if name.lower() == "authorization"]

    async with anyenv.http_session(headers={session_name: "Bearer old"}):
        assert await sent() == ["Bearer old"]
        assert await sent(headers={"Authorization": "Bearer new"}) == ["Bearer new"]
        assert await sent(headers={"AUTHORIZATION": "Bearer new"}) == ["Bearer new"]
        assert await sent(api_key="k") == ["Bearer k"]
        assert await sent(api_key="k", auth_type="header", auth_header_name="AUTHORIZATION") == [
            "k"
        ]
    assert await sent(headers={session_name: "Bearer a"}, api_key="k") == ["Bearer k"]


# Pyodide


class _FakeJsError(Exception):
    def __init__(self, message: str, *, name: str = "Error") -> None:
        super().__init__(message)
        self.name = name


class _FakeJsResponse:
    def __init__(
        self,
        status: int,
        headers: dict[str, str],
        body: bytes | None,
        *,
        status_text: str = "",
        stuck: _FakeAbortController | None = None,
    ) -> None:
        self.status = status
        self.statusText = status_text
        self.headers = _FakeHeaders(headers)
        self.body = _FakeBody(body, stuck) if body is not None else None


class _FakeBody:
    """A stream of single bytes; with `stuck` it never ends, until that is aborted."""

    def __init__(self, body: bytes, stuck: _FakeAbortController | None) -> None:
        self._chunks = [bytes([byte]) for byte in body]
        self._stuck = stuck

    def getReader(self) -> _FakeBody:  # noqa: N802
        return self

    async def read(self) -> Any:
        if self._chunks:
            chunk = self._chunks.pop(0)
            return SimpleNamespace(done=False, value=SimpleNamespace(to_bytes=lambda: chunk))
        if self._stuck:
            await self._stuck.wait()
        return SimpleNamespace(done=True)


class _FakeAbortController:
    def __init__(self) -> None:
        self.signal = self
        self._aborted: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def abort(self, reason: Exception) -> None:
        self._aborted.set_exception(reason)

    async def wait(self) -> None:
        await self._aborted


class _FakeHeaders:
    def __init__(self, headers: dict[str, str]) -> None:
        self._headers = headers

    def entries(self) -> Iterator[tuple[str, str]]:
        return iter(self._headers.items())


@pytest.fixture
def fake_pyodide(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Pretend to run under Pyodide 314.x, with a `js.fetch` that records its calls."""
    import importlib.util
    import types

    # Import the httpx flavours before faking the platform: on emscripten, httpx2 imports
    # its own fetch transport (httpx2-jsfetch, not installed here). Otherwise the test
    # only passed when an earlier test had imported httpx2 in the same process.
    for name in ("httpx2", "httpx"):
        if importlib.util.find_spec(name) is not None:
            importlib.import_module(name)

    calls: list[tuple[str, dict[str, Any]]] = []

    async def fetch(url: str, options: dict[str, Any]) -> _FakeJsResponse:
        calls.append((url, options))
        if url.endswith("/fail"):
            msg = "TypeError: Failed to fetch"
            raise _FakeJsError(msg, name="TypeError")
        if url.endswith("/timeout"):
            await options["signal"].wait()
        if url.endswith("/stuck"):
            return _FakeJsResponse(200, {}, b"abc", stuck=options["signal"])
        if url.endswith("/empty"):
            return _FakeJsResponse(204, {}, None)
        if url.endswith("/not-found"):
            return _FakeJsResponse(
                404,
                {"content-type": "text/plain"},
                b"missing",
                status_text="Not Found",
            )
        if url.endswith("/custom-reason"):
            return _FakeJsResponse(
                200,
                {"content-type": "text/plain"},
                b"ok",
                status_text="All Good",
            )
        # The browser has decoded the gzip body already.
        return _FakeJsResponse(
            200,
            {
                "content-type": "application/json",
                "content-encoding": "gzip",
                "content-length": "1",
                "transfer-encoding": "chunked",
            },
            b'{"via": "fetch"}',
        )

    js = types.ModuleType("js")
    js.fetch = fetch  # type: ignore[attr-defined]
    js.AbortController = types.SimpleNamespace(  # type: ignore[attr-defined]
        new=_FakeAbortController
    )
    js.DOMException = types.SimpleNamespace(  # type: ignore[attr-defined]
        new=lambda message, name: _FakeJsError(message, name=name)
    )
    ffi = types.ModuleType("pyodide.ffi")
    ffi.to_js = lambda value, **kwargs: value  # type: ignore[attr-defined]
    js.Object = types.SimpleNamespace(fromEntries=dict)  # type: ignore[attr-defined]
    pyodide = types.ModuleType("pyodide")
    pyodide.ffi = ffi  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "js", js)
    monkeypatch.setitem(sys.modules, "pyodide", pyodide)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)
    monkeypatch.setattr(sys, "platform", "emscripten")
    return calls


async def test_pyodide_uses_fetch_transport(
    fake_pyodide: list[tuple[str, dict[str, Any]]], httpx_flavour: str
) -> None:
    """Pyodide uses fetch transport."""
    resp = await anyenv.get("https://example.com/data", headers={"X-A": "1"})
    assert resp.json() == {"via": "fetch"}
    assert "content-encoding" not in resp.headers
    assert "transfer-encoding" not in resp.headers
    url, options = fake_pyodide[-1]
    assert url == "https://example.com/data"
    assert options["method"] == "GET"
    assert options["mode"] == "cors"
    assert options["redirect"] == "follow"
    assert options["headers"]["x-a"] == "1"
    assert "body" not in options  # fetch() refuses a body on GET
    assert (await anyenv.get("https://example.com/empty")).content == b""

    await anyenv.post("https://example.com/post", json={"a": 1})
    _, options = fake_pyodide[-1]
    assert options["body"] == b'{"a":1}'

    async with anyenv.http_session(base_url="https://example.com") as s:
        assert await s.get_json("/x") == {"via": "fetch"}
    assert fake_pyodide[-1][0] == "https://example.com/x"


async def test_pyodide_timeout_signal_and_error(
    fake_pyodide: list[tuple[str, dict[str, Any]]], httpx_flavour: str
) -> None:
    """No answer, or no more data, for the time of the timeout is a RequestError."""
    for path in ("timeout", "stuck"):
        with pytest.raises(RequestError, match=r"no data for 0\.01 s") as exc_info:
            await anyenv.get(f"https://example.com/{path}", timeout=0.01)
        assert type(exc_info.value.__cause__).__name__ == "TimeoutException"


@pytest.mark.parametrize(
    ("options", "timeout"), [({}, 30), ({"timeout": 2.5}, 2.5), ({"timeout": None}, None)]
)
async def test_pyodide_timeout_applies_to_each_step(
    fake_pyodide: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
    options: dict[str, Any],
    timeout: float | None,
) -> None:
    """The timer starts again for each chunk, so a long download is not stopped."""
    loop = asyncio.get_running_loop()
    timers: list[tuple[float, asyncio.TimerHandle]] = []
    call_later = loop.call_later

    def record(delay: float, callback: Any, *args: Any, **kwargs: Any) -> asyncio.TimerHandle:
        handle = call_later(delay, callback, *args, **kwargs)
        if getattr(callback, "__name__", "") == "abort":
            assert all(timer.cancelled() for _, timer in timers)
            timers.append((delay, handle))
        return handle

    monkeypatch.setattr(loop, "call_later", record)
    body = (await anyenv.get("https://example.com/data", **options)).content
    steps = 2 + len(body)  # the answer, one per byte, the end
    assert [delay for delay, _ in timers] == ([timeout] * steps if timeout else [])
    assert all(timer.cancelled() for _, timer in timers)


async def test_pyodide_status_text_and_http_error(
    fake_pyodide: list[tuple[str, dict[str, Any]]], httpx_flavour: str
) -> None:
    """Pyodide preserves statusText and raises ResponseError on 4xx/5xx."""
    resp = await anyenv.get("https://example.com/custom-reason")
    assert resp.reason == "All Good"

    with pytest.raises(ResponseError) as exc_info:
        await anyenv.get("https://example.com/not-found")
    assert exc_info.value.status_code == 404  # noqa: PLR2004
    assert exc_info.value.response.text == "missing"


async def test_pyodide_fetch_failure_is_request_error(
    fake_pyodide: list[tuple[str, dict[str, Any]]],
) -> None:
    """Pyodide fetch failure is request error."""
    with pytest.raises(RequestError):
        await anyenv.get("https://example.com/fail")


def test_pyodide_transport_is_not_used_elsewhere() -> None:
    """Pyodide transport is not used elsewhere."""
    from anyenv.http.httpx_backend import get_js_transport_class
    from anyenv.http.session import CacheSettings, create_client

    client, mod = create_client(CacheSettings.create(False))
    assert not isinstance(client._transport, get_js_transport_class(mod.__name__))  # noqa: SLF001


async def test_session_is_not_used_from_another_event_loop(
    server: _Server, server_url: str
) -> None:
    """Code running on another loop (run_sync copies the context) gets its own client."""
    from anyenv.http.session import current_session

    async def elsewhere() -> Any:
        return current_session(), await anyenv.get_json(f"{server_url}/json")

    async with anyenv.http_session() as session:
        await session.get(f"{server_url}/json")
        other, data = await asyncio.to_thread(anyenv.run_sync, elsewhere())
    assert other is None
    assert data == {"ok": True}
    assert server.connections == 2  # noqa: PLR2004


async def test_closed_session_accepts_nothing_and_drops_its_loop() -> None:
    """A closed session takes no more calls and doesn't keep its event loop alive."""
    async with anyenv.http_session() as session:
        assert session.accepts(None, None, None)
    assert not session.accepts(None, None, None)
    assert session._loop is None  # noqa: SLF001
