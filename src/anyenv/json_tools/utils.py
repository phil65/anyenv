"""Utility functions for JSON serialization and deserialization."""

import datetime as dt
import importlib.util
import math
from typing import Any


def handle_datetimes(data: Any, naive_utc: bool) -> Any:
    """Attach UTC to naive datetime objects when ``naive_utc=True``.

    When ``naive_utc=False`` this is a no-op so serializers emit naive datetimes as
    ISO strings without a timezone suffix (matching orjson/meteorjson).
    """
    if not naive_utc:
        return data

    def _convert(obj: Any) -> Any:
        if isinstance(obj, dt.datetime):
            return obj.replace(tzinfo=dt.UTC) if obj.tzinfo is None else obj
        if isinstance(obj, dict):
            return {_convert(key): _convert(value) for key, value in obj.items()}
        if isinstance(obj, list):
            return [_convert(item) for item in obj]
        if isinstance(obj, tuple):
            return tuple(_convert(item) for item in obj)
        if isinstance(obj, set):
            return {_convert(item) for item in obj}
        return obj

    return _convert(data)


def json_keys(data: Any) -> Any:
    """Recursively replace the dict keys None, True and False with their JSON names."""
    if isinstance(data, dict):
        names = {None: "null", True: "true", False: "false"}
        return {
            names[key] if key is None or isinstance(key, bool) else key: json_keys(value)
            for key, value in data.items()
        }
    if isinstance(data, list | tuple):
        return [json_keys(item) for item in data]
    return data


def replace_non_finite_floats(data: Any) -> Any:
    """Recursively replace NaN and Infinity floats with None (valid RFC 8259 JSON)."""
    seen: set[int] = set()

    def _convert(obj: Any) -> Any:
        if isinstance(obj, float):
            return None if not math.isfinite(obj) else obj
        if isinstance(obj, dict):
            obj_id = id(obj)
            if obj_id in seen:
                msg = "Circular reference detected"
                raise ValueError(msg)
            seen.add(obj_id)
            try:
                return {key: _convert(value) for key, value in obj.items()}
            finally:
                seen.discard(obj_id)
        if isinstance(obj, list | tuple):
            obj_id = id(obj)
            if obj_id in seen:
                msg = "Circular reference detected"
                raise ValueError(msg)
            seen.add(obj_id)
            try:
                converted = [_convert(item) for item in obj]
                return tuple(converted) if isinstance(obj, tuple) else converted
            finally:
                seen.discard(obj_id)
        return obj

    return _convert(data)


def prepare_numpy_arrays(data: Any) -> Any:
    """Recursively convert NumPy arrays to Python lists.

    This function detects if NumPy is available and, if so, handles converting
    NumPy arrays to native Python types for JSON serialization.
    """
    # Check if numpy is available
    numpy_available = importlib.util.find_spec("numpy") is not None
    if not numpy_available:
        return data

    import numpy as np  # type: ignore[import-not-found]

    # Define a recursive conversion function
    def _convert(obj: Any) -> Any:  # noqa: PLR0911
        # Convert numpy arrays to lists
        if isinstance(obj, np.ndarray):
            return obj.tolist()
        # Convert numpy scalar types to Python scalars
        if isinstance(
            obj,
            np.integer
            | np.int_
            | np.intc
            | np.intp
            | np.int8
            | np.int16
            | np.int32
            | np.int64
            | np.uint8
            | np.uint16
            | np.uint32
            | np.uint64,
        ):
            return int(obj)
        if isinstance(obj, np.float16 | np.float32 | np.float64):  # np.float_
            return float(obj)
        if isinstance(obj, (np.bool_)):
            return bool(obj)
        # Handle nested dictionaries
        if isinstance(obj, dict):
            return {key: _convert(value) for key, value in obj.items()}
        # Handle lists, tuples, and sets
        if isinstance(obj, list | tuple | set):
            return [_convert(item) for item in obj]
        # Return other types as-is
        return obj

    return _convert(data)
