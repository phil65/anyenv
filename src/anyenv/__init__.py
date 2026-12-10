"""AnyEnv: main package.

Compatibility layer for some basic operations to allow painless operation in PyOdide
and Python pre-releases.
"""

from typing import TYPE_CHECKING

from anyenv._lazy import lazy_exports


__title__ = "AnyEnv"

__author__ = "Philipp Temminghoff"
__author_email__ = "philipptemminghoff@googlemail.com"
__copyright__ = "Copyright (c) 2025 Philipp Temminghoff"
__license__ = "MIT"
__url__ = "https://github.com/phil65/anyenv"


# Everything below loads on first access (``anyenv.get_json``, ``from anyenv import
# load_json``), so ``import anyenv`` or ``import anyenv.json_tools`` doesn't pay for the
# HTTP layer, process management, os_commands and universal-pathlib.
if TYPE_CHECKING:
    from importlib.metadata import version  # noqa: F401  # reachable as ``anyenv.version``

    __version__: str

    from anyenv.async_run import (
        run_sync,
        run_sync_in_thread,
        gather,
        run_in_thread,
        call_and_gather,
    )
    from anyenv.download.functional import (
        download,
        download_sync,
        get,
        get_bytes,
        get_bytes_sync,
        get_json,
        get_json_sync,
        get_sync,
        get_text,
        get_text_sync,
        post,
        post_sync,
        request,
        request_sync,
        post_json,
        post_json_sync,
    )
    from anyenv.download.exceptions import RequestError, ResponseError, HttpError
    from anyenv.calling import (
        ThreadGroup,
        method_spawner,
        function_spawner,
        MultiEventHandler,
    )
    from anyenv.package_install.functional import install, install_sync
    from anyenv.testing import open_in_playground
    from anyenv.json_tools import load_json, JsonLoadError, dump_json, JsonDumpError
    from anyenv.toml_tools import load_toml, TomlLoadError, dump_toml, TomlDumpError
    from anyenv.download.base import HttpResponse
    from anyenv.download.session import DEFAULT_TIMEOUT, HttpSession, http_session
    from anyenv.os_commands import get_os_command_provider
    from anyenv.process_manager import ProcessManager, ProcessOutput, RunningProcess
    from anyenv.processes import create_process, create_shell_process


def _version() -> str:
    from importlib.metadata import version

    return version("anyenv")


if not TYPE_CHECKING:
    import importlib

    __getattr__, __dir__ = lazy_exports(
        __name__,
        {
            "importlib.metadata": ("version",),
            "anyenv.async_run": (
                "run_sync",
                "run_sync_in_thread",
                "gather",
                "run_in_thread",
                "call_and_gather",
            ),
            "anyenv.download.functional": (
                "download",
                "download_sync",
                "get",
                "get_bytes",
                "get_bytes_sync",
                "get_json",
                "get_json_sync",
                "get_sync",
                "get_text",
                "get_text_sync",
                "post",
                "post_sync",
                "request",
                "request_sync",
                "post_json",
                "post_json_sync",
            ),
            "anyenv.download.exceptions": ("RequestError", "ResponseError", "HttpError"),
            "anyenv.calling": (
                "ThreadGroup",
                "method_spawner",
                "function_spawner",
                "MultiEventHandler",
            ),
            "anyenv.package_install.functional": ("install", "install_sync"),
            "anyenv.testing": ("open_in_playground",),
            "anyenv.json_tools": ("load_json", "JsonLoadError", "dump_json", "JsonDumpError"),
            "anyenv.toml_tools": ("load_toml", "TomlLoadError", "dump_toml", "TomlDumpError"),
            "anyenv.download.base": ("HttpResponse",),
            "anyenv.download.session": ("DEFAULT_TIMEOUT", "HttpSession", "http_session"),
            "anyenv.os_commands": ("get_os_command_provider",),
            "anyenv.process_manager": ("ProcessManager", "ProcessOutput", "RunningProcess"),
            "anyenv.processes": ("create_process", "create_shell_process"),
        },
        computed={"__version__": _version},
    )

    # ``anyenv.download`` is both a subpackage and the re-exported ``download()``. The
    # import system binds a submodule on its parent package when it first loads it, which
    # would shadow the function once anything imports ``anyenv.download.*``. Load the
    # (light) subpackage now and drop that binding: ``anyenv.download`` stays the
    # function, as with the eager imports.
    importlib.import_module("anyenv.download")
    del globals()["download"]
    del importlib

__all__ = [
    "DEFAULT_TIMEOUT",
    "HttpError",
    "HttpResponse",
    "HttpSession",
    "JsonDumpError",
    "JsonLoadError",
    "MultiEventHandler",
    "ProcessManager",
    "ProcessOutput",
    "RequestError",
    "ResponseError",
    "RunningProcess",
    "ThreadGroup",
    "TomlDumpError",
    "TomlLoadError",
    "__version__",
    "call_and_gather",
    "create_process",
    "create_shell_process",
    "download",
    "download_sync",
    "dump_json",
    "dump_toml",
    "function_spawner",
    "gather",
    "get",
    "get_bytes",
    "get_bytes_sync",
    "get_json",
    "get_json_sync",
    "get_os_command_provider",
    "get_sync",
    "get_text",
    "get_text_sync",
    "http_session",
    "install",
    "install_sync",
    "load_json",
    "load_toml",
    "method_spawner",
    "open_in_playground",
    "post",
    "post_json",
    "post_json_sync",
    "post_sync",
    "request",
    "request_sync",
    "run_in_thread",
    "run_sync",
    "run_sync_in_thread",
]
