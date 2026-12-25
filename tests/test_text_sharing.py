"""Text sharing services, with a local server in their place."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import TYPE_CHECKING, Any

import pytest

import anyenv
from anyenv.text_sharing.opencode import Message, MessagePart, OpenCodeSharer
from anyenv.text_sharing.paste_rs import PasteRsSharer


if TYPE_CHECKING:
    from collections.abc import Iterator


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive, as the real services

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.startswith("/paste"):
            status, body = int(self.path[-3:]), b"https://paste.rs/abc"
        else:
            status, body = 200, json.dumps({"secret": "s", "url": "https://x/s/1"}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def url() -> Iterator[str]:
    """The URL of the server."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_opencode_share_sync_works_more_than_once(url: str) -> None:
    """Each call has an event loop of its own."""
    sharer = OpenCodeSharer(api_url=url)
    for _ in range(3):
        assert sharer.share_sync("text").url == "https://x/s/1"


async def test_opencode_uses_one_client_in_a_with_block(url: str) -> None:
    """Outside of it, each call has its own."""
    sharer = OpenCodeSharer(api_url=url)
    async with sharer:
        assert (await sharer.share("text")).url == "https://x/s/1"
        assert not sharer._client.is_closed  # noqa: SLF001
    assert (
        await sharer.share_conversation([Message("user", [MessagePart("text", "text")])])
    ).url == "https://x/s/1"


@pytest.mark.parametrize("status", [200, 206])
def test_paste_rs_reports_a_cut_off_text(
    url: str, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Status 206: only the beginning was stored."""
    request = anyenv.request

    async def local_request(method: Any, _url: str, **options: Any) -> Any:
        return await request(method, f"{url}/paste/{status}", **options)

    monkeypatch.setattr(anyenv, "request", local_request)
    if status == 200:  # noqa: PLR2004
        assert PasteRsSharer().share_sync("text").url == "https://paste.rs/abc.txt"
    else:
        with pytest.raises(RuntimeError, match=r"only its beginning.*https://paste\.rs/abc"):
            PasteRsSharer().share_sync("text")
