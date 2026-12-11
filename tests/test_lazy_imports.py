"""Lazy re-exports in the package ``__init__`` (``anyenv._lazy``).

``anyenv`` loads its exports on first access, so ``import anyenv`` and
``import anyenv.json_tools`` don't pay for the HTTP layer, process management,
os_commands and universal-pathlib. These tests keep the public API as it was with
eager imports (``public_api_snapshot.json``: every public name of a fresh
``import anyenv`` before the switch), keep the ``TYPE_CHECKING`` block, the export
table and ``__all__`` in step, and check the import costs in fresh interpreters.
"""

import ast
from concurrent.futures import ThreadPoolExecutor
import importlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import anyenv


SNAPSHOT: list[str] = json.loads((Path(__file__).parent / "public_api_snapshot.json").read_text())[
    "anyenv"
]
# Public names that are neither re-exports nor in ``__all__``.
EXTRA_PUBLIC = {"version"}
# Modules ``import anyenv`` may load: the package and its lazy-export helper.
LIGHT_IMPORT = {"anyenv", "anyenv._lazy"}
SRC = Path(anyenv.__file__ or "").parent


def _run(code: str, *args: str) -> str:
    env = {**os.environ, "PYDANTIC_DISABLE_PLUGINS": "__all__"}
    result = subprocess.run(
        [sys.executable, "-c", code, *args], capture_output=True, text=True, check=False, env=env
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _declared() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """The ``TYPE_CHECKING`` imports and the ``lazy_exports`` table, module -> names."""
    tree = ast.parse((SRC / "__init__.py").read_text())
    type_checking: dict[str, list[str]] = {}
    table: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for stmt in node.body:
                if isinstance(stmt, ast.ImportFrom) and stmt.module:
                    names = type_checking.setdefault(stmt.module, [])
                    names.extend(alias.name for alias in stmt.names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "lazy_exports":
            exports = node.args[1]
            assert isinstance(exports, ast.Dict)
            for key, value in zip(exports.keys, exports.values, strict=True):
                assert isinstance(key, ast.Constant)
                assert isinstance(value, ast.Tuple)
                table[key.value] = [ast.literal_eval(elt) for elt in value.elts]
    return type_checking, table


def test_type_checking_block_matches_export_table() -> None:
    """Type checkers see exactly the names the package resolves at runtime."""
    type_checking, table = _declared()
    assert table
    assert {m: sorted(n) for m, n in type_checking.items()} == {
        m: sorted(n) for m, n in table.items()
    }


def test_all_matches_exports() -> None:
    """``__all__`` lists every export (and ``__version__``), each once, all in ``dir()``."""
    _, table = _declared()
    exported = {name for names in table.values() for name in names}
    assert len(anyenv.__all__) == len(set(anyenv.__all__))
    assert set(anyenv.__all__) == (exported | {"__version__"}) - EXTRA_PUBLIC
    assert set(anyenv.__all__) <= set(dir(anyenv))


def test_exports_resolve_to_their_source() -> None:
    """Each export is the very object its source module defines."""
    _, table = _declared()
    for source, names in table.items():
        origin = importlib.import_module(source)
        for name in names:
            assert getattr(anyenv, name) is getattr(origin, name), f"anyenv.{name}"


def test_snapshot_names_still_resolve() -> None:
    """Every public name of the eager ``__init__`` still works, attribute and from-import."""
    for name in SNAPSHOT:
        assert getattr(anyenv, name) is not None, f"anyenv.{name}"
    assert set(SNAPSHOT) <= set(dir(anyenv))
    # From a cold start: ``from anyenv import a, b, ...`` for all of them at once.
    names = ", ".join(SNAPSHOT)
    _run(f"from anyenv import {names}")


def test_version_and_metadata() -> None:
    """``__version__`` is computed on first access; the other metadata is plain."""
    out = _run(
        "import anyenv, importlib.metadata as m; print(anyenv.__version__ == m.version('anyenv'))"
    )
    assert out.strip() == "True"
    assert anyenv.__title__ == "AnyEnv"


def test_unknown_names_raise_attribute_error() -> None:
    """Unknown names are AttributeErrors (``hasattr`` works), unknown from-imports ImportErrors."""
    assert not hasattr(anyenv, "no_such_name")
    assert not hasattr(anyenv, "NoSuchClass")
    assert getattr(anyenv, "__wrapped__", None) is None
    with pytest.raises(ImportError):
        exec("from anyenv import no_such_name", {})


def test_submodules_resolve_as_attributes() -> None:
    """``anyenv.processes`` worked when the eager ``__init__`` had imported it."""
    out = _run("import anyenv; print(anyenv.processes.__name__, anyenv.json_tools.__name__)")
    assert out.split() == ["anyenv.processes", "anyenv.json_tools"]


@pytest.mark.parametrize(
    "first",
    [
        "import anyenv.http.session",
        "from anyenv.http.functional import get",
        "import anyenv.http",
        "",
    ],
)
def test_download_is_the_function(first: str) -> None:
    """``anyenv.download`` is ``download()``, also after the HTTP subpackage loads."""
    code = (
        f"{first}\n"
        "import anyenv\n"
        "from anyenv import download\n"
        "from anyenv.http.functional import download as function\n"
        "assert anyenv.download is function, anyenv.download\n"
        "assert download is function, download\n"
    )
    _run(code)


def test_download_is_no_subpackage() -> None:
    """The HTTP layer lives in ``anyenv.http``; ``anyenv.download`` is no module anymore."""
    out = _run(
        "import importlib.util, sys, anyenv\n"
        "import anyenv.http\n"
        "print(importlib.util.find_spec('anyenv.download') is None)\n"
        "print('anyenv.download' in sys.modules, callable(anyenv.download))\n"
        "try:\n"
        "    import anyenv.download.session\n"
        "except ModuleNotFoundError:\n"
        "    print('gone')\n"
    )
    assert out.split() == ["True", "False", "True", "gone"]


def test_import_anyenv_is_light() -> None:
    """``import anyenv`` loads no submodule beyond the lazy-export helper."""
    out = _run(
        "import sys, anyenv\n"
        "print(sorted(m for m in sys.modules if m.startswith(('anyenv', 'upath', 'fsspec',"
        " 'httpx', 'anyio', 'pydantic'))))"
    )
    assert set(ast.literal_eval(out)) == LIGHT_IMPORT


def test_json_tools_import_skips_the_rest() -> None:
    """``import anyenv.json_tools`` (what aclientp needs) loads only JSON modules."""
    out = _run(
        "import sys, anyenv.json_tools\n"
        "print(sorted(m for m in sys.modules if m.startswith(('anyenv', 'upath', 'fsspec',"
        " 'httpx', 'anyio'))))"
    )
    loaded = set(ast.literal_eval(out)) - LIGHT_IMPORT
    assert loaded, "json_tools itself is loaded"
    assert all(m.startswith(("anyenv.json_tools", "anyenv.parse_errors")) for m in loaded), loaded


def test_load_json_from_a_cold_start() -> None:
    """``from anyenv import load_json, dump_json`` works on its own and round-trips."""
    out = _run(
        "from anyenv import load_json, dump_json, JsonLoadError\n"
        "print(load_json(dump_json({'a': [1, 2]}))['a'])\n"
        "try:\n"
        "    load_json('{')\n"
        "except JsonLoadError:\n"
        "    print('error')\n"
    )
    assert out.split() == ["[1,", "2]", "error"]


def _modules() -> list[str]:
    """Every module of the package, by dotted name."""
    modules = []
    for path in sorted(SRC.rglob("*.py")):
        parts = path.relative_to(SRC.parent).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        modules.append(".".join(parts))
    return modules


# Optional backends and platform-only modules: importing them needs what they wrap.
_OPTIONAL = {
    "anyenv.http.httpx_backend.js_transport": "pyodide",
    "anyenv.package_install.micropip_install": "pyodide",
    "anyenv.json_tools.msgspec_provider.provider": "msgspec",
    "anyenv.json_tools.orjson_provider.provider": "meteorjson",
    "anyenv.json_tools.pydantic_provider.provider": "pydantic_core",
    "anyenv.toml_tools.pytomlpp_provider.provider": "pytomlpp",
    "anyenv.toml_tools.rtoml_provider.provider": "rtoml",
    "anyenv.toml_tools.toml_rs_provider.provider": "toml_rs",
}


def test_modules_import_standalone() -> None:
    """Each module imports on its own in a fresh interpreter.

    The eager ``__init__`` fixed one import order for everything; lazy loading must
    not uncover import cycles or modules that only worked because a sibling loaded first.
    """
    code = "import importlib, sys\nimportlib.import_module(sys.argv[1])\n"
    env = {**os.environ, "PYDANTIC_DISABLE_PLUGINS": "__all__"}
    modules = [
        m
        for m in _modules()
        if m not in _OPTIONAL or importlib.util.find_spec(_OPTIONAL[m]) is not None
    ]

    def check(module: str) -> tuple[str, str] | None:
        result = subprocess.run(
            [sys.executable, "-c", code, module],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        return (module, result.stderr) if result.returncode else None

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        failures = [f for f in pool.map(check, modules) if f]
    assert not failures, failures
