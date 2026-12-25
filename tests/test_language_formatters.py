"""Tests for the language formatters."""

from pathlib import Path
import sys
from unittest.mock import MagicMock

import pytest

from anyenv.language_formatters._python import PythonRuffFormatter


exxec = pytest.importorskip("exxec")


def _formatter(**result: object) -> PythonRuffFormatter:
    """A formatter whose commands all give the same result."""
    from exxec.models import ExecutionResult

    env = MagicMock(spec=exxec.ExecutionEnvironment)
    env.__aenter__.return_value = env
    env.execute_command.return_value = ExecutionResult(duration=0.1, **result)  # type: ignore[arg-type]
    return PythonRuffFormatter(env)


async def test_output_of_a_failed_command_is_kept():
    """Linters print their findings to stdout and exit with 1."""
    formatter = _formatter(
        result=None, success=False, stdout="F401 unused import", error_type="CommandError"
    )
    lint = await formatter.lint(Path("a.py"))
    assert not lint.success
    assert lint.output == "F401 unused import"
    both = await formatter.format_and_lint(Path("a.py"))
    assert both.format_result.output == both.lint_result.output == "F401 unused import"


@pytest.mark.parametrize(
    ("result", "stdout", "expected"),
    [("result", "out", "out"), ("result", None, "result"), (None, None, "")],
)
async def test_output_of_a_command(result: str | None, stdout: str | None, expected: str):
    """The output is stdout, else the result, else empty."""
    formatter = _formatter(result=result, success=True, stdout=stdout)
    assert (await formatter.lint(Path("a.py"))).output == expected


class _ContainerStandIn(exxec.ExecutionEnvironment):
    """Stand-in for a container/remote environment with an isolated filesystem."""

    def __init__(self, root: Path, *, already_started: bool = False) -> None:
        super().__init__()
        self.root = root
        self.enter_count = 0
        self.commands: list[str] = []
        self._started = already_started
        self._active = already_started

    @property
    def sandbox_id(self) -> str | None:
        return "standin-container" if self._started else None

    async def __aenter__(self):
        self.enter_count += 1
        self._active = True
        self._started = True
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self._active = False
        self._started = False

    def get_fs(self):
        from fsspec.implementations.dirfs import DirFileSystem  # type: ignore[import-untyped]
        from upathtools.filesystems import AsyncLocalFileSystem

        return DirFileSystem(str(self.root), AsyncLocalFileSystem())

    async def execute_command(self, command: str, *, timeout: float | None = None):
        import shlex

        from exxec.models import ExecutionResult

        if not self._active:
            return ExecutionResult(
                result=None,
                duration=0.0,
                success=False,
                error="Container not active",
                error_type="RuntimeError",
            )
        self.commands.append(command)
        parts = shlex.split(command)
        target = parts[-1]
        # Only files inside the container's workspace exist here.
        candidate = self.root / target
        if not candidate.is_file():
            return ExecutionResult(
                result=None,
                duration=0.0,
                success=False,
                stderr=f"No such file: {target}",
                error_type="CommandError",
            )
        # Simulate formatting by appending a marker when not a check-only command.
        if "--check" not in parts and "--dry-run" not in parts:
            data = candidate.read_bytes()
            candidate.write_bytes(data)
        return ExecutionResult(result="", stdout="", stderr="", duration=0.01, success=True)

    async def execute(self, code: str):  # pragma: no cover
        raise NotImplementedError

    async def execute_stream(self, code: str):  # pragma: no cover
        raise NotImplementedError
        yield  # type: ignore[misc]

    async def execute_command_stream(self, command: str):  # pragma: no cover
        raise NotImplementedError
        yield  # type: ignore[misc]

    async def stream_code(self, code: str, *, timeout: float | None = None):  # pragma: no cover
        raise NotImplementedError
        yield  # type: ignore[misc]

    async def stream_command(
        self, command: str, *, timeout: float | None = None
    ):  # pragma: no cover
        raise NotImplementedError
        yield  # type: ignore[misc]


@pytest.mark.parametrize(
    ("formatter_cls_path", "language", "expected_ext"),
    [
        ("anyenv.language_formatters._web:PrettierFormatter", "yaml", ".yaml"),
        ("anyenv.language_formatters._web:PrettierFormatter", "yml", ".yml"),
        ("anyenv.language_formatters._web:PrettierFormatter", "css", ".css"),
        ("anyenv.language_formatters._web:PrettierFormatter", "markdown", ".md"),
        ("anyenv.language_formatters._web:PrettierFormatter", "graphql", ".graphql"),
        ("anyenv.language_formatters._web:BiomeFormatter", "json", ".json"),
        ("anyenv.language_formatters._web:BiomeFormatter", "tsx", ".tsx"),
        ("anyenv.language_formatters._web:BiomeFormatter", "jsx", ".jsx"),
        ("anyenv.language_formatters._web:BiomeFormatter", "javascript", ".js"),
        ("anyenv.language_formatters._systems:ClangFormatFormatter", "cpp", ".cpp"),
        ("anyenv.language_formatters._systems:ClangFormatFormatter", "c++", ".cpp"),
        ("anyenv.language_formatters._systems:ClangFormatFormatter", "c", ".c"),
        ("anyenv.language_formatters._elixir:ElixirFormatter", "heex", ".heex"),
        ("anyenv.language_formatters._elixir:ElixirFormatter", "exs", ".exs"),
    ],
)
async def test_format_string_uses_extension_for_language(
    tmp_path: Path, formatter_cls_path: str, language: str, expected_ext: str
):
    """Multi-language formatters pick the temp file extension from `language`."""
    import importlib

    module_name, cls_name = formatter_cls_path.split(":")
    cls = getattr(importlib.import_module(module_name), cls_name)
    env = _ContainerStandIn(tmp_path)
    formatter = cls(env)

    fmt = await formatter.format_string("content\n", language)
    assert fmt.success
    assert env.commands[-1].endswith(expected_ext)

    lint = await formatter.lint_string("content\n", language)
    assert lint.success
    assert env.commands[-1].endswith(expected_ext)


async def test_multi_language_formatter_requires_known_language(tmp_path: Path):
    """Multi-language formatters refuse to guess when `language` is omitted or unknown."""
    from anyenv.language_formatters._elixir import ElixirFormatter
    from anyenv.language_formatters._systems import ClangFormatFormatter
    from anyenv.language_formatters._web import BiomeFormatter, PrettierFormatter

    env = _ContainerStandIn(tmp_path)
    for cls in (BiomeFormatter, PrettierFormatter, ClangFormatFormatter, ElixirFormatter):
        formatter = cls(env)
        with pytest.raises(ValueError, match="language"):
            await formatter.format_string("x", None)
        with pytest.raises(ValueError, match="Unsupported language"):
            await formatter.lint_string("x", "cobol")


async def test_format_string_preserves_utf8_and_crlf(tmp_path: Path):
    """Temporary files are written and read as UTF-8 bytes without altering CRLF."""
    env = _ContainerStandIn(tmp_path)
    formatter = PythonRuffFormatter(env)
    original = "# café über\r\nx = 1\r\n"

    result = await formatter.format_string(original, "python")
    assert result.success
    assert result.output == original


async def test_container_session_entered_once_and_cleans_up(tmp_path: Path):
    """format_and_lint_string() uses one env session, writes inside env, and cleans up."""
    env = _ContainerStandIn(tmp_path)
    formatter = PythonRuffFormatter(env)

    result = await formatter.format_and_lint_string("x = 1\n", "python")
    assert result.success
    assert env.enter_count == 1
    assert list(tmp_path.iterdir()) == []


async def test_already_open_sandbox_is_not_reentered(tmp_path: Path):
    """An environment that is already active (has a sandbox_id) is not re-entered."""
    env = _ContainerStandIn(tmp_path, already_started=True)
    formatter = PythonRuffFormatter(env)

    result = await formatter.format_string("x = 1\n", "python")
    assert result.success
    assert env.enter_count == 0


async def test_rust_formatter_edition_and_clippy_commands(tmp_path: Path):
    """RustFormatter reads Cargo.toml edition, uses --manifest-path, and rustfmt for strings."""
    import shlex

    from anyenv.language_formatters._systems import RustFormatter

    main_rs = str(Path("crates/demo/src/main.rs"))  # backslashes on Windows
    manifest = str(Path("crates/demo/Cargo.toml"))

    (tmp_path / "Cargo.toml").write_text(
        '[workspace.package]\nedition = "2024"\n', encoding="utf-8"
    )
    crate = tmp_path / "crates" / "demo"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\nedition.workspace = true\n',
        encoding="utf-8",
    )
    rs_file = crate / "src" / "main.rs"
    rs_file.write_text("async fn f() {}\n", encoding="utf-8")

    env = _ContainerStandIn(tmp_path)
    rust = RustFormatter(env)

    # 1. format() resolves workspace-inherited edition and passes --edition 2024
    await rust.format(Path("crates/demo/src/main.rs"))
    fmt_parts = shlex.split(env.commands[-1])
    assert fmt_parts == ["rustfmt", "--edition", "2024", main_rs]

    # 2. lint() runs cargo clippy --manifest-path without extra file args
    await rust.lint(Path("crates/demo/src/main.rs"), fix=False)
    lint_parts = shlex.split(env.commands[-1])
    assert lint_parts == ["cargo", "clippy", "--manifest-path", manifest]

    # 3. lint(fix=True) adds --fix --allow-dirty --allow-staged --allow-no-vcs
    await rust.lint(Path("crates/demo/src/main.rs"), fix=True)
    fix_parts = shlex.split(env.commands[-1])
    assert fix_parts == [
        "cargo",
        "clippy",
        "--fix",
        "--allow-dirty",
        "--allow-staged",
        "--allow-no-vcs",
        "--manifest-path",
        manifest,
    ]

    # 4. lint_string() uses rustfmt --check, never cargo clippy (even when Cargo.toml exists)
    await rust.lint_string("async fn f() {}\n", "rust")
    str_lint_parts = shlex.split(env.commands[-1])
    assert str_lint_parts[:4] == ["rustfmt", "--edition", "2024", "--check"]

    # 5. Direct edition in Cargo.toml is respected
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    await rust.format(Path("crates/demo/src/main.rs"))
    assert shlex.split(env.commands[-1]) == [
        "rustfmt",
        "--edition",
        "2021",
        main_rs,
    ]

    # 6. Standalone file without Cargo.toml defaults to edition 2024 and lints with rustfmt
    standalone_dir = tmp_path / "standalone"
    standalone_dir.mkdir()
    (standalone_dir / "solo.rs").write_text("async fn f() {}\n", encoding="utf-8")
    standalone_env = _ContainerStandIn(standalone_dir)
    standalone_rust = RustFormatter(standalone_env)
    await standalone_rust.format(Path("solo.rs"))
    assert shlex.split(standalone_env.commands[-1]) == ["rustfmt", "--edition", "2024", "solo.rs"]
    await standalone_rust.lint(Path("solo.rs"), fix=False)
    assert shlex.split(standalone_env.commands[-1]) == [
        "rustfmt",
        "--edition",
        "2024",
        "--check",
        "solo.rs",
    ]
    await standalone_rust.lint(Path("solo.rs"), fix=True)
    assert shlex.split(standalone_env.commands[-1]) == ["rustfmt", "--edition", "2024", "solo.rs"]


@pytest.mark.skipif(
    sys.platform == "win32", reason="commands are quoted for a POSIX shell, not for cmd.exe"
)
async def test_rust_formatter_real_cli(tmp_path: Path):
    """Real rustfmt and cargo clippy succeed on Rust 2024 code and async fn strings."""
    import shutil

    from anyenv.language_formatters._systems import RustFormatter

    if not (shutil.which("rustfmt") and shutil.which("cargo")):
        pytest.skip("rustfmt/cargo not installed")

    (tmp_path / "src").mkdir()
    (tmp_path / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2024"\n',
        encoding="utf-8",
    )
    main_rs = tmp_path / "src" / "main.rs"
    main_rs.write_text('fn main() {\n    println!("hi");\n}\n', encoding="utf-8")

    rust = RustFormatter("local")
    lint_result = await rust.lint(main_rs)
    assert lint_result.success, lint_result.errors

    fmt_result = await rust.format_string("async fn f(){}\n", "rust")
    assert fmt_result.success, fmt_result.errors
    assert fmt_result.output.strip() == "async fn f() {}"

    str_lint = await rust.lint_string("async fn f() {}\n", "rust")
    assert str_lint.success, str_lint.errors


async def test_biome_formatter_real_cli():
    """Real biome formats JSON and TSX using the right language extensions."""
    import shutil

    from anyenv.language_formatters._web import BiomeFormatter

    if not shutil.which("biome"):
        pytest.skip("biome not installed")

    biome = BiomeFormatter("local")
    json_res = await biome.format_string('[{"a": 1}]\n', "json")
    assert json_res.success, json_res.errors
    assert '"a"' in json_res.output
    assert ";" not in json_res.output

    tsx_res = await biome.format_string("const a = <b>hi</b>\n", "tsx")
    assert tsx_res.success, tsx_res.errors
    assert "<b>hi</b>" in tsx_res.output
