"""HTTP caching layer for the httpx backends, built on hishel's cache transport.

hishel stores the raw (still content-encoded) body of a response together with
its ``Content-Encoding`` header. Such an entry is only readable by a client that
supports the same encoding: an entry written by httpx2 on Python 3.14+ (which
decodes zstd via ``compression.zstd``) comes back as undecodable zstd bytes in an
environment without zstd support. hishel also only applies a TTL when an entry is
written, so a caller asking for a shorter TTL would still be served older data.

The storage and the transports here extend hishel's ``AsyncCacheTransport``:

- ``DecodingTransport`` sits below the cache and decodes response bodies before
  they are stored, so cache entries are portable between environments. It also
  stamps each stored response with the time it was fetched.
- The storage keeps only the method of a request; its URL and headers are part of the key,
  which is a hash. After a redirect, the final URL is stored with the response, without
  credentials and signatures.
- ``GuardTransport`` sits above the cache, passes the requested TTL to hishel
  and validates every cache hit. A hit that is older than the requested TTL,
  uses an encoding this client cannot decode, or whose body cannot be read is
  removed and fetched again instead of being returned (or raising).
"""

import contextlib
import functools
import hashlib
import logging
import pathlib
import re
import time
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    import os
    from types import ModuleType

    import hishel
    import httpx2 as httpx

    from anyenv.http.http_types import CacheType


logger = logging.getLogger(__name__)

# Versioned name: a new one for each change of what is stored.
CACHE_DB_NAME = "anyenv_cache_v3.db"
_OLD_DB_NAMES = ("anyenv_cache_hishel2.db", "anyenv_cache.db")
_OLD_DEFAULT_DB_NAME = "http_cache.db"  # also used by others, so only in our own directory

STORED_AT_HEADER = "x-anyenv-stored-at"
"""Response header holding the UNIX time at which a cached response was fetched."""

FINAL_URL_HEADER = "x-anyenv-url"
"""Response header holding the URL of a cached response that came after a redirect."""

_FIRST_URL = "anyenv_first_url"
"""Entry of the ``caching`` extension: the URL before any redirect, to which ``key`` belongs."""

_SIGNATURE_PARAM = re.compile(
    r"x-(amz|goog)-.*|(.*[_-])?(api|access)?(key|token|secret|password|sig|signature|jwt|auth)",
    re.IGNORECASE,
)

CACHEABLE_METHODS = frozenset({"GET", "HEAD"})
_HOP_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding"})


# Request headers that don't select a different response (or change per request).
# Every other header, credentials and custom API-key headers included, is part of
# the key: one identity's response must never be served to another.
_KEY_IGNORED_HEADERS = frozenset({
    "accept-encoding",  # bodies are stored decoded
    "baggage",
    "connection",
    "content-length",
    "host",  # part of the URL
    "keep-alive",
    "sentry-trace",
    "te",
    "traceparent",
    "tracestate",
    "user-agent",
    "x-request-id",
})


def cache_key(method: str, url: str, headers: Iterable[tuple[str, str]] = ()) -> str:
    """Return the storage key for a request.

    Without headers that select the response, it's hishel's default scheme.
    """
    selecting = sorted(
        (name.lower(), value)
        for name, value in headers
        if name.lower() not in _KEY_IGNORED_HEADERS
        and not (name.lower() == "accept" and value == "*/*")
    )
    parts = [f"{method} {url}", *(f"{name}: {value}" for name, value in selecting)]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _lasting_url(url: httpx.URL) -> str:
    """The URL without what signs it: that is for one request and soon outdated."""
    kept = [(k, v) for k, v in url.params.multi_items() if not _SIGNATURE_PARAM.fullmatch(k)]
    if len(kept) != len(url.params.multi_items()):
        url = url.copy_with(params=kept or None)
    return str(url.copy_with(username="", password="") if url.userinfo else url)


def get_storage(
    cache_backend: CacheType, cache_dir: str | os.PathLike[str], cache_ttl: int
) -> hishel.AsyncSqliteStorage:
    """Return the hishel storage for a cache backend ("file" / "sqlite": on disk; "memory")."""
    match cache_backend:
        case "sqlite" | "file":
            path = pathlib.Path(cache_dir) / CACHE_DB_NAME
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _remove_old_files(path.parent)
            # Private, like the files that sqlite puts next to it with the same permissions.
            with contextlib.suppress(OSError):  # then hishel doesn't cache
                path.touch(mode=0o600)
                path.chmod(0o600)
            return _storage_class()(database_path=str(path), default_ttl=cache_ttl)
        case "memory":
            # Given as a path, hishel would create a file named ":memory:" in ./.cache.
            import sqlite3

            import anysqlite

            conn = anysqlite.Connection(sqlite3.connect(":memory:", check_same_thread=False))
            return _storage_class()(connection=conn, default_ttl=cache_ttl)
        case _:
            msg = f"Invalid cache backend: {cache_backend}"
            raise ValueError(msg)


def _remove_old_files(directory: pathlib.Path) -> None:
    """Delete the databases of older versions, which are not used any more."""
    from appdirs import user_cache_dir  # type: ignore[import-untyped]

    names = _OLD_DB_NAMES
    if directory == pathlib.Path(user_cache_dir("anyenv", False)):
        names = (*names, _OLD_DEFAULT_DB_NAME)
    for name in names:
        for suffix in ("", "-wal", "-shm", "-journal"):
            file = directory / f"{name}{suffix}"
            try:
                file.unlink(missing_ok=True)
            except OSError:  # on Windows, while an older version uses it
                logger.debug("Could not delete the old cache %s", file, exc_info=True)


@functools.cache
def _storage_class() -> type[hishel.AsyncSqliteStorage]:
    import hishel

    class Storage(hishel.AsyncSqliteStorage):
        """Stores a response without the URL and the headers of its request.

        They are not needed: the key stands for them, and hishel only compares the method.
        """

        async def create_entry(
            self,
            request: hishel.Request,
            response: hishel.Response,
            key: str,
            *,
            ttl: float | None = None,
            tti: float | None = None,
        ) -> hishel.Entry:
            request = hishel.Request(method=request.method, url="")
            return await super().create_entry(request, response, key, ttl=ttl, tti=tti)

    return Storage


def _content_codings(headers: httpx.Headers) -> list[str]:
    values = headers.get_list("content-encoding", split_commas=True)
    return [v.strip().lower() for v in values if v.strip().lower() not in ("", "identity")]


@functools.cache
def get_cache_client_class(httpx_name: str, hishel_name: str) -> Callable[..., httpx.AsyncClient]:
    """Return an ``AsyncClient`` subclass for given httpx flavour that caches responses.

    Args:
        httpx_name: Module name of the httpx flavour ("httpx" or "httpx2")
        hishel_name: Module name of the matching hishel integration
    """
    import importlib

    httpx_mod: ModuleType = importlib.import_module(httpx_name)
    hishel_mod: ModuleType = importlib.import_module(hishel_name)
    decoders: dict[str, Any] = importlib.import_module(f"{httpx_name}._decoders").SUPPORTED_DECODERS

    class DecodingTransport(httpx_mod.AsyncBaseTransport):  # type: ignore[name-defined,misc]
        """Decode bodies of cacheable responses before hishel stores them."""

        def __init__(self, next_transport: httpx.AsyncBaseTransport) -> None:
            self.next_transport = next_transport

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            response = await self.next_transport.handle_async_request(request)
            if request.method not in CACHEABLE_METHODS or not response.is_success:
                return response
            if _content_codings(response.headers):
                try:
                    content = await response.aread()  # decodes according to the headers
                finally:
                    await response.aclose()
                headers = [
                    (k, v)
                    for k, v in response.headers.multi_items()
                    if k.lower() not in _HOP_HEADERS
                ]
                headers.append(("content-length", str(len(content))))
                response = httpx_mod.Response(
                    status_code=response.status_code,
                    headers=headers,
                    content=content,
                    request=request,
                    extensions=dict(response.extensions),
                )
            response.headers[STORED_AT_HEADER] = repr(time.time())
            response.headers.pop(FINAL_URL_HEADER, None)
            first_url = request.extensions.get("caching", {}).get(_FIRST_URL)
            if first_url not in (None, str(request.url)):
                response.headers[FINAL_URL_HEADER] = _lasting_url(request.url)
            return response

        async def aclose(self) -> None:
            await self.next_transport.aclose()

    class GuardTransport(httpx_mod.AsyncBaseTransport):  # type: ignore[name-defined,misc]
        """Apply the requested TTL and turn unusable cache hits into cache misses."""

        def __init__(
            self,
            next_transport: httpx.AsyncBaseTransport,
            storage: hishel.AsyncBaseStorage,
            ttl: float | None,
        ) -> None:
            self.cache_transport = hishel_mod.AsyncCacheTransport(
                next_transport=DecodingTransport(next_transport), storage=storage
            )
            self.storage = storage
            self.ttl = ttl

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.method not in CACHEABLE_METHODS:
                return await self.cache_transport.handle_async_request(request)
            key = cache_key(request.method, str(request.url), request.headers.multi_items())
            overrides = dict(request.extensions.get("caching", {}))
            overrides.setdefault("key", key)
            overrides.setdefault("ttl", self.ttl)
            # httpx copies this to the request for the target of a redirect, whose answer is
            # stored as that of the first URL.
            overrides.setdefault(_FIRST_URL, str(request.url))
            request.extensions = {**request.extensions, "caching": overrides}
            key = overrides["key"]

            response = await self.cache_transport.handle_async_request(request)
            if not (response.extensions.get("caching") or {}).get("from_cache"):
                return response
            if reason := await self._unusable_reason(response):
                url = request.url
                logger.debug("Discarding cached response for %s%s: %s", url.host, url.path, reason)
                await response.aclose()
                await self._drop(key)
                response = await self.cache_transport.handle_async_request(request)
            elif final_url := response.headers.get(FINAL_URL_HEADER):
                request.url = httpx_mod.URL(final_url)  # which is `response.url`
            return response

        async def _unusable_reason(self, response: httpx.Response) -> str | None:
            if self.ttl is not None and (stamp := response.headers.get(STORED_AT_HEADER)):
                try:
                    age = time.time() - float(stamp)
                except ValueError:
                    return f"invalid {STORED_AT_HEADER} header {stamp!r}"
                if age > self.ttl:
                    return f"older than {self.ttl}s"
            if unsupported := [c for c in _content_codings(response.headers) if c not in decoders]:
                return f"unsupported content encoding {unsupported}"
            try:
                # Make sure the stored body can be read and decoded completely.
                await response.aread()
            except Exception as exc:  # noqa: BLE001
                return f"unreadable body ({exc!r})"
            return None

        async def _drop(self, key: str) -> None:
            try:
                for entry in await self.storage.get_entries(key):
                    await self.storage.remove_entry(entry.id)
            except Exception:
                logger.debug("Could not remove cache entry %s", key, exc_info=True)

        async def aclose(self) -> None:
            await self.cache_transport.aclose()

    class CacheClient(httpx_mod.AsyncClient):  # type: ignore[name-defined,misc]
        """``AsyncClient`` whose transports (including proxy mounts) cache responses."""

        def __init__(
            self,
            *args: Any,
            storage: hishel.AsyncBaseStorage,
            ttl: float | None = None,
            **kwargs: Any,
        ) -> None:
            # Set before super().__init__, which creates the transports.
            self._anyenv_storage = storage
            self._anyenv_ttl = ttl
            super().__init__(*args, **kwargs)

        def _wrap(self, transport: httpx.AsyncBaseTransport) -> httpx.AsyncBaseTransport:
            return GuardTransport(transport, self._anyenv_storage, self._anyenv_ttl)

        def _init_transport(self, *args: Any, **kwargs: Any) -> httpx.AsyncBaseTransport:
            if kwargs.get("transport") is not None:
                return self._wrap(kwargs["transport"])
            return self._wrap(super()._init_transport(*args, **kwargs))

        def _init_proxy_transport(self, *args: Any, **kwargs: Any) -> httpx.AsyncBaseTransport:
            return self._wrap(super()._init_proxy_transport(*args, **kwargs))

    return CacheClient
