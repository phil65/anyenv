"""Helper functions for AnyEnv."""

import io
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from collections.abc import Callable
    import types


def get_object_name(fn: Callable[..., Any] | types.ModuleType, fallback: str = "<unknown>") -> str:
    """Get the name of a function."""
    name = getattr(fn, "__name__", None)
    if name is None:
        return fallback
    assert isinstance(name, str)
    return name


def get_object_qualname(
    fn: Callable[..., Any] | types.ModuleType, fallback: str = "<unknown>"
) -> str:
    """Get the qualified name of a function."""
    name = getattr(fn, "__qualname__", None)
    if name is None:
        return fallback
    assert isinstance(name, str)
    return name


def read_input(data: Any) -> Any:
    """What a parser gets for its input: the content of a file object, else the data itself.

    Text files (TextIOWrapper) and paths are left to the providers, which report invalid
    UTF-8 in them as a load error.

    Raises:
        TypeError: If the data is neither text, bytes, a path nor a file object
    """
    if isinstance(data, str | bytes | io.TextIOWrapper):
        return data
    if hasattr(data, "read_bytes"):  # a Path or UPath
        return data
    if isinstance(data, os.PathLike):
        return Path(data)
    if isinstance(data, bytearray | memoryview):
        return bytes(data)
    if callable(read := getattr(data, "read", None)):
        return read_input(read())
    msg = f"Expected text, bytes, a file object or a path, got {type(data).__name__}"
    raise TypeError(msg)
