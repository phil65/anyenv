import importlib.machinery
import subprocess
import sys
import types

import pytest

import anyenv
from anyenv.package_install.pip_install import PipInstaller


async def test_install_uses_micropip_under_pyodide(monkeypatch: pytest.MonkeyPatch) -> None:
    """Under Pyodide (sys.platform == 'emscripten'), install() delegates to micropip."""
    installed: list[str] = []
    uninstalled: list[str] = []

    async def fake_install(spec: str) -> None:
        installed.append(spec)

    micropip = types.ModuleType("micropip")
    micropip.__spec__ = importlib.machinery.ModuleSpec("micropip", None)
    micropip.install = fake_install  # type: ignore[attr-defined]
    micropip.uninstall = uninstalled.append  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "micropip", micropip)
    monkeypatch.setattr(sys, "platform", "emscripten")

    # Package not yet installed
    await anyenv.install("definitely-not-installed-pkg", version="1.2.3")
    assert installed == ["definitely-not-installed-pkg==1.2.3"]
    assert uninstalled == []

    # Upgrade an already-installed package (anyenv itself is installed)
    await anyenv.install("anyenv", upgrade=True)
    assert uninstalled == ["anyenv"]
    assert installed[-1] == "anyenv"


@pytest.mark.parametrize(
    ("version", "spec"),
    [("2.0", "pkg==2.0"), ("~=2.0", "pkg~=2.0"), (">=2", "pkg>=2"), ("!=2", "pkg!=2")],
)
async def test_version_operators(monkeypatch: pytest.MonkeyPatch, version: str, spec: str) -> None:
    """Pip gets the version as given, or `==` if there is no operator."""
    commands: list[list[str]] = []

    async def run_process(command: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr("anyio.run_process", run_process)
    await PipInstaller().install("pkg", version)
    assert commands[0][-1] == spec


async def test_version_operators_reach_the_installer(monkeypatch: pytest.MonkeyPatch) -> None:
    """`install()` and micropip know the same operators."""
    installed: list[str] = []

    async def fake_install(spec: str) -> None:
        installed.append(spec)

    micropip = types.ModuleType("micropip")
    micropip.__spec__ = importlib.machinery.ModuleSpec("micropip", None)
    micropip.install = fake_install  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "micropip", micropip)
    monkeypatch.setattr(sys, "platform", "emscripten")
    await anyenv.install("definitely-not-installed-pkg", version="~=1.2")
    assert installed == ["definitely-not-installed-pkg~=1.2"]
