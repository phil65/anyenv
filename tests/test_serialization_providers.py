"""JSON and TOML providers: the same contract for every backend.

``load_json`` / ``dump_json`` / ``load_toml`` / ``dump_toml`` pick the best installed
backend; the fallbacks must behave like the default one where it matters (round trips,
options) and raise anyenv's own errors (``JsonLoadError`` & co.), never the backend's.
"""

import dataclasses
import datetime as dt
import enum
from importlib.util import find_spec
import io
import os
import subprocess
import sys
from typing import TYPE_CHECKING, Any
import uuid

import pytest

from anyenv import (
    JsonDumpError,
    JsonLoadError,
    TomlDumpError,
    TomlLoadError,
    dump_json,
    dump_toml,
    load_json,
    load_toml,
)
from anyenv.json_tools import get_json_provider
from anyenv.toml_tools import get_toml_provider


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from anyenv.json_tools import BackendType as JsonBackend
    from anyenv.toml_tools import BackendType as TomlBackend


JSON_BACKENDS: list[JsonBackend] = ["orjson", "pydantic", "msgspec", "stdlib"]
# There are no wheels of meteorjson for free-threaded Python.
INSTALLED_JSON_BACKENDS = [b for b in JSON_BACKENDS if b != "orjson" or find_spec("meteorjson")]
TOML_BACKENDS: list[TomlBackend] = ["toml_rs", "rtoml", "tomllib"]
TOML_WRITERS: list[TomlBackend] = ["toml_rs", "rtoml", "tomllib"]  # tomllib: tomli-w
DATA = {"b": 1, "a": [1, 2.5, None, True, "ü"], "nested": {"z": {}, "y": []}}


def _json_provider(backend: JsonBackend) -> Any:
    try:
        return get_json_provider(backend)
    except ImportError:
        pytest.skip(f"{backend} not installed")


def _toml_provider(backend: TomlBackend) -> Any:
    try:
        return get_toml_provider(backend)
    except ImportError:
        pytest.skip(f"{backend} not installed")


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_round_trip(backend: JsonBackend) -> None:
    """Dumped data loads back unchanged, compact and indented, from str and bytes."""
    provider = _json_provider(backend)
    for indent in (False, True):
        text = provider.dump_json(DATA, indent=indent)
        assert provider.load_json(text) == DATA
        assert provider.load_json(text.encode()) == DATA
        assert load_json(text, backend=backend) == DATA


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_load_from_text_file(backend: JsonBackend, tmp_path: Path) -> None:
    """An open text file is read and parsed."""
    path = tmp_path / "data.json"
    path.write_text('{"a": [1, 2]}', encoding="utf-8")
    with path.open(encoding="utf-8") as f:
        assert _json_provider(backend).load_json(f) == {"a": [1, 2]}


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_indent_and_sort_keys(backend: JsonBackend) -> None:
    """`indent` gives two-space indentation, `sort_keys` sorts nested keys."""
    provider = _json_provider(backend)
    text = provider.dump_json({"b": 1, "a": {"d": 1, "c": 2}}, indent=True, sort_keys=True)
    assert text == '{\n  "a": {\n    "c": 2,\n    "d": 1\n  },\n  "b": 1\n}'
    assert "\n" not in provider.dump_json({"b": 1, "a": 2})


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_naive_utc(backend: JsonBackend) -> None:
    """`naive_utc` writes a naive datetime as UTC."""
    text = _json_provider(backend).dump_json(
        {"t": dt.datetime(2024, 1, 2, 3, 4, 5)},
        naive_utc=True,
    )
    parsed = load_json(text)["t"]
    assert dt.datetime.fromisoformat(parsed) == dt.datetime(2024, 1, 2, 3, 4, 5, tzinfo=dt.UTC)


@pytest.mark.parametrize("backend", JSON_BACKENDS)
@pytest.mark.parametrize("text", ['{"a": ', "", "[1,]", '{"a" 1}'])
def test_json_invalid_input_raises_json_load_error(backend: JsonBackend, text: str) -> None:
    """Malformed JSON raises JsonLoadError carrying the source."""
    provider = _json_provider(backend)
    with pytest.raises(JsonLoadError) as exc_info:
        provider.load_json(text)
    assert exc_info.value.source_content == text
    assert str(exc_info.value).startswith("Invalid JSON")


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_invalid_utf8_raises_json_load_error(backend: JsonBackend) -> None:
    """Undecodable bytes are invalid JSON like any other, for every backend."""
    with pytest.raises(JsonLoadError):
        _json_provider(backend).load_json(b'{"a": "\xff"}')


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_unserializable_raises_json_dump_error(backend: JsonBackend) -> None:
    """An object no backend can serialize raises JsonDumpError."""
    with pytest.raises(JsonDumpError):
        _json_provider(backend).dump_json({"a": object()})


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_naive_datetime_as_iso(backend: JsonBackend) -> None:
    """Naive datetimes serialize as ISO strings without a TZ suffix on every backend."""
    text = _json_provider(backend).dump_json({"t": dt.datetime(2024, 1, 2, 3, 4, 5)})
    assert text == '{"t":"2024-01-02T03:04:05"}'


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_date_time_and_uuid(backend: JsonBackend) -> None:
    """date, time and UUID serialize identically across every backend."""
    provider = _json_provider(backend)
    uid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    payload = {"d": dt.date(2024, 1, 2), "t": dt.time(3, 4, 5), "u": uid}
    expected = '{"d":"2024-01-02","t":"03:04:05","u":"12345678-1234-5678-1234-567812345678"}'
    assert provider.dump_json(payload) == expected
    assert provider.dump_json(payload, sort_keys=True) == expected


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_non_finite_floats(backend: JsonBackend) -> None:
    """NaN and Infinity dump as null and are rejected on load by every backend."""
    provider = _json_provider(backend)
    payload = {"nan": float("nan"), "inf": float("inf"), "ninf": float("-inf"), "ok": 1.5}
    for sort_keys in (False, True):
        text = provider.dump_json(payload, sort_keys=sort_keys)
        assert provider.load_json(text) == {"nan": None, "inf": None, "ninf": None, "ok": 1.5}
    for bad in ("NaN", "Infinity", "-Infinity", '{"x": NaN}'):
        with pytest.raises(JsonLoadError):
            provider.load_json(bad)


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_non_ascii_is_not_escaped(backend: JsonBackend) -> None:
    """Non-ASCII text is emitted directly as UTF-8, never ASCII-escaped."""
    text = _json_provider(backend).dump_json({"s": "ü日本語"})
    assert text == '{"s":"ü日本語"}'


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_circular_reference_raises_json_dump_error(backend: JsonBackend) -> None:
    """Circular containers raise JsonDumpError on every backend."""
    data: dict[str, Any] = {}
    data["self"] = data
    with pytest.raises(JsonDumpError):
        _json_provider(backend).dump_json(data)


def test_json_unknown_backend() -> None:
    """An unknown backend name is a ValueError."""
    with pytest.raises(ValueError, match="Unknown backend"):
        get_json_provider("nope")  # type: ignore[arg-type]


def test_load_json_validates_return_type() -> None:
    """`return_type` validates the parsed data."""
    assert load_json("[1, 2]", return_type=list) == [1, 2]
    with pytest.raises(TypeError):
        load_json('{"a": 1}', return_type=list)


def test_dump_json_auto_backend() -> None:
    """The auto-selected backend round-trips."""
    assert load_json(dump_json(DATA, sort_keys=True)) == DATA


TOML_TEXT = 'title = "x"\n\n[owner]\nname = "ü"\nnums = [1, 2]\n'
TOML_DATA = {"title": "x", "owner": {"name": "ü", "nums": [1, 2]}}


@pytest.mark.parametrize("backend", TOML_BACKENDS)
def test_toml_load_sources(backend: TomlBackend, tmp_path: Path) -> None:
    """str, bytes, a path and an open text file all load."""
    provider = _toml_provider(backend)
    path = tmp_path / "data.toml"
    path.write_text(TOML_TEXT, encoding="utf-8")
    assert provider.load_toml(TOML_TEXT) == TOML_DATA
    assert provider.load_toml(TOML_TEXT.encode()) == TOML_DATA
    assert provider.load_toml(path) == TOML_DATA
    with path.open(encoding="utf-8") as f:
        assert provider.load_toml(f) == TOML_DATA


@pytest.mark.parametrize("backend", TOML_BACKENDS)
def test_toml_missing_file(backend: TomlBackend, tmp_path: Path) -> None:
    """A missing file is an I/O error across all TOML backends."""
    provider = _toml_provider(backend)
    with pytest.raises(FileNotFoundError):
        provider.load_toml(tmp_path / "missing.toml")


@pytest.mark.parametrize("backend", TOML_BACKENDS)
def test_toml_invalid_input_raises_toml_load_error(backend: TomlBackend, tmp_path: Path) -> None:
    """Malformed TOML raises TomlLoadError with line, source and path."""
    provider = _toml_provider(backend)
    with pytest.raises(TomlLoadError) as exc_info:
        provider.load_toml("a = 1\na = 2")
    assert exc_info.value.line == 2  # noqa: PLR2004
    assert exc_info.value.source_content == "a = 1\na = 2"
    path = tmp_path / "bad.toml"
    path.write_text("a = \n", encoding="utf-8")
    with pytest.raises(TomlLoadError) as exc_info:
        provider.load_toml(path)
    assert exc_info.value.source_path == path
    assert exc_info.value.line == 1


@pytest.mark.parametrize("backend", TOML_BACKENDS)
def test_toml_invalid_utf8_raises_toml_load_error(backend: TomlBackend) -> None:
    """TOML must be UTF-8: undecodable bytes are a TomlLoadError, for every backend."""
    with pytest.raises(TomlLoadError):
        _toml_provider(backend).load_toml(b'a = "\xff"')


@pytest.mark.parametrize("backend", TOML_WRITERS)
def test_toml_round_trip(backend: TomlBackend) -> None:
    """Dumped data loads back unchanged, plain and pretty."""
    provider = _toml_provider(backend)
    for pretty in (False, True):
        assert provider.load_toml(provider.dump_toml(TOML_DATA, pretty=pretty)) == TOML_DATA


@pytest.mark.parametrize("backend", TOML_WRITERS)
def test_toml_unserializable_raises_toml_dump_error(backend: TomlBackend) -> None:
    """An object TOML can't hold raises TomlDumpError."""
    with pytest.raises(TomlDumpError):
        _toml_provider(backend).dump_toml({"a": object()})


@pytest.mark.parametrize("backend", TOML_WRITERS)
@pytest.mark.parametrize(
    "data", [{"a": None}, {"a": {"b": [1, None]}}, {"a": [{"b": None}]}, {"a": {None: 1}}]
)
def test_toml_none_raises_toml_dump_error(backend: TomlBackend, data: object) -> None:
    """TOML has no null: a None is an error, not a missing key or the string "null"."""
    with pytest.raises(TomlDumpError):
        _toml_provider(backend).dump_toml(data)


@pytest.mark.parametrize("data", [{1: "int key"}, [1, 2], "text"])
def test_tomli_w_invalid_documents_raise_toml_dump_error(data: object) -> None:
    """The tomllib backend's writer (tomli-w) raises TomlDumpError, not its own errors."""
    with pytest.raises(TomlDumpError):
        get_toml_provider("tomllib").dump_toml(data)


def test_load_toml_with_return_type_and_auto_dump() -> None:
    """`return_type` validates; the auto backend round-trips."""
    assert load_toml(TOML_TEXT, return_type=dict) == TOML_DATA
    assert load_toml(dump_toml(TOML_DATA)) == TOML_DATA


def test_plain_install_writes_toml() -> None:
    """Without toml-rs, rtoml and pytomlpp, ``dump_toml`` writes through tomli-w."""
    code = (
        "import sys\n"
        "for name in ('toml_rs', 'rtoml', 'pytomlpp'):\n"
        "    sys.modules[name] = None  # not installed\n"
        "from anyenv.toml_tools import dump_toml, get_toml_provider, load_toml\n"
        "from anyenv.toml_tools.tomllib_provider import TomlLibProvider\n"
        "assert get_toml_provider() is TomlLibProvider, get_toml_provider()\n"
        "assert load_toml(dump_toml({'a': {'b': [1, 2]}})) == {'a': {'b': [1, 2]}}\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("backend", TOML_BACKENDS)
def test_toml_load_upath(backend: TomlBackend, tmp_path: Path) -> None:
    """UPaths load (local and remote); a broken one names its URL in the error."""
    from upath import UPath

    provider = _toml_provider(backend)
    local = UPath(tmp_path / "data.toml")
    local.write_text(TOML_TEXT, encoding="utf-8")
    assert provider.load_toml(local) == TOML_DATA
    remote = UPath(f"memory://{tmp_path.name}/{backend}/bad.toml")
    remote.write_text("a = \n", encoding="utf-8")
    with pytest.raises(TomlLoadError) as exc_info:
        provider.load_toml(remote)
    assert exc_info.value.source_path == str(remote)


def test_toml_tools_do_not_load_upath() -> None:
    """Loading TOML from text doesn't import universal-pathlib (and fsspec)."""
    code = (
        "import sys\n"
        "from anyenv.toml_tools import get_toml_provider\n"
        "for backend in ('toml_rs', 'rtoml', 'tomllib'):\n"
        "    try:\n"
        "        provider = get_toml_provider(backend)\n"
        "    except ImportError:\n"
        "        continue\n"
        "    assert provider.load_toml('a = 1') == {'a': 1}\n"
        "    try:\n"
        "        provider.load_toml('a = ')\n"
        "    except Exception:\n"
        "        pass\n"
        "assert 'upath' not in sys.modules, 'upath loaded'\n"
        "assert 'fsspec' not in sys.modules, 'fsspec loaded'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_orjson_itself_is_never_imported() -> None:
    """The orjson backend and auto mode use meteorjson, never a plain orjson.

    orjson has unpatched vulnerabilities; it may be installed by other packages.
    """
    import subprocess
    import sys

    code = (
        "import sys, anyenv\n"
        "from anyenv.json_tools import get_json_provider\n"
        "anyenv.dump_json(anyenv.load_json('{\"a\": 1}'))\n"
        "try:\n"
        "    get_json_provider('orjson').load_json('{}')\n"
        "except ImportError:\n"
        "    pass\n"
        "assert 'orjson' not in sys.modules, 'orjson was imported'\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


@dataclasses.dataclass
class Point:
    """A point."""

    x: int = 1


class Color(enum.Enum):
    """A color."""

    RED = "red"


FILE_TYPES: list[Callable[[bytes], Any]] = [
    io.BytesIO,
    lambda content: io.StringIO(content.decode()),
    lambda content: io.BufferedReader(io.BytesIO(content)),
    bytearray,
    memoryview,
]


@pytest.mark.parametrize("file_type", FILE_TYPES)
def test_load_from_file_objects(file_type: Callable[[bytes], Any], tmp_path: Path) -> None:
    """Any file object, text or binary, and other bytes-like objects."""
    for json_backend in INSTALLED_JSON_BACKENDS:
        assert load_json(file_type('["ü"]'.encode()), backend=json_backend) == ["ü"]
    for toml_backend in TOML_BACKENDS:
        assert load_toml(file_type('a = "ü"'.encode()), backend=toml_backend) == {"a": "ü"}
    file = tmp_path / "file"
    file.write_bytes(b"[1]")
    with file.open("rb") as binary:
        assert load_json(binary) == [1]
    file.write_bytes(b"a = 1")
    with file.open("rb") as binary:
        assert load_toml(binary) == {"a": 1}
    (entry,) = os.scandir(tmp_path)  # a path, but no Path
    assert load_toml(entry) == {"a": 1}  # type: ignore[arg-type]


@pytest.mark.parametrize("data", [None, 1, {"a": 1}, object()])
def test_load_from_other_objects_raises_load_error(data: Any) -> None:
    """With all backends, and instead of returning None."""
    for toml_backend in TOML_BACKENDS:
        with pytest.raises(TomlLoadError, match="Expected text, bytes, a file object or a path"):
            load_toml(data, backend=toml_backend)
    for json_backend in INSTALLED_JSON_BACKENDS:
        with pytest.raises(JsonLoadError, match="Expected text, bytes, a file object or a path"):
            load_json(data, backend=json_backend)


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_numbers(backend: JsonBackend) -> None:
    """Numbers as keys, and whole numbers above 64 bits (which orjson only reads as float)."""
    provider = _json_provider(backend)
    assert provider.dump_json({1: 2, 2.5: 3}) == '{"1":2,"2.5":3}'
    number = 12345678901234567890123
    assert provider.dump_json({"b": number, "a": 1}, sort_keys=True) == f'{{"a":1,"b":{number}}}'
    assert provider.dump_json({1: number}) == f'{{"1":{number}}}'
    assert provider.load_json(str(number)) == (float(number) if backend == "orjson" else number)


@pytest.mark.parametrize("backend", ["orjson", "pydantic", "msgspec"])
def test_json_other_keys(backend: JsonBackend) -> None:
    """Dates and enums as keys."""
    provider = _json_provider(backend)
    data = {dt.date(2026, 1, 2): 1, Color.RED: 2}
    assert load_json(provider.dump_json(data)) == {"2026-01-02": 1, "red": 2}


@pytest.mark.parametrize("backend", JSON_BACKENDS)
@pytest.mark.parametrize("indent", [False, True])
def test_json_keys_none_and_bool(backend: JsonBackend, indent: bool) -> None:
    """They are written like the values None and True, a string stays as it is."""
    data = {"None": 1, "a": [{None: 2}], "b": ({True: None, False: 3},)}
    text = _json_provider(backend).dump_json(data, indent=indent)
    assert load_json(text) == {
        "None": 1,
        "a": [{"null": 2}],
        "b": [{"true": None, "false": 3}],
    }


@pytest.mark.parametrize("backend", ["orjson", "pydantic", "msgspec"])
def test_json_sort_keys_of_other_types(backend: JsonBackend) -> None:
    """They are sorted as they are written."""
    data = {"b": {10: 1, 9: 2}, "a": 1, None: 3}
    text = _json_provider(backend).dump_json(data, sort_keys=True)
    assert text == '{"a":1,"b":{"10":1,"9":2},"null":3}'


@pytest.mark.parametrize("backend", ["orjson", "pydantic", "msgspec"])
def test_json_naive_utc_in_keys(backend: JsonBackend) -> None:
    """As in values."""
    time = dt.datetime(2026, 1, 2, 3)
    data = {time: [{time.replace(tzinfo=dt.UTC): 1}]}
    text = _json_provider(backend).dump_json(data, naive_utc=True).replace("Z", "+00:00")
    assert text == '{"2026-01-02T03:00:00+00:00":[{"2026-01-02T03:00:00+00:00":1}]}'


def test_json_unsupported_keys_and_values_still_fail() -> None:
    """The second try of the orjson backend is only for other keys."""
    pytest.importorskip("meteorjson")
    for data in ({(1, 2): 3}, {1: object()}, {"a": object()}):
        with pytest.raises(JsonDumpError):
            dump_json(data, backend="orjson")


@pytest.mark.parametrize("backend", ["orjson", "pydantic", "msgspec"])
def test_json_sort_keys_with_objects(
    backend: JsonBackend, caplog: pytest.LogCaptureFixture
) -> None:
    """Sorting accepts the same objects as dumping in the order of the data."""
    provider = _json_provider(backend)
    data = {"b": Point(), "a": Color.RED, "c": float("nan"), "d": uuid.UUID(int=1)}
    text = f'{{"a":"red","b":{{"x":1}},"c":null,"d":"{uuid.UUID(int=1)}"}}'
    assert provider.dump_json(data, sort_keys=True) == text
    assert load_json(provider.dump_json(data, sort_keys=True, indent=True)) == load_json(text)
    assert not caplog.records


@pytest.mark.parametrize("backend", JSON_BACKENDS)
def test_json_input_the_parser_cannot_handle(backend: JsonBackend) -> None:
    """Too deep nesting and half of a surrogate pair are load errors, too."""
    provider = _json_provider(backend)
    with pytest.raises(JsonLoadError):
        provider.load_json("[" * 100_000)
    if backend != "stdlib":  # which accepts it
        with pytest.raises(JsonLoadError):
            provider.load_json('"\ud800"')


@pytest.mark.parametrize("backend", ["toml_rs", "rtoml"])
def test_toml_lone_surrogate_raises_toml_load_error(backend: TomlBackend) -> None:
    """Like invalid UTF-8."""
    with pytest.raises(TomlLoadError):
        _toml_provider(backend).load_toml('a = "\ud800"')
