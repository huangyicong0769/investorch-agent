"""Strict JSON intake and one versioned wire error."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any, NoReturn


class CliError(Exception):
    def __init__(
        self, code: str, message: str, *, exit_code: int = 2, details: dict | None = None, retryable: bool = False
    ):
        super().__init__(message)
        self.exit_code = exit_code
        self.error = {"code": code, "message": message, "retryable": retryable, "details": details or {}}


def _invalid(*_) -> NoReturn:
    raise ValueError("Invalid JSON")


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        _invalid()
    return values


def _finite(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _invalid()
    return number


def decode_json(text: str) -> Any:
    try:
        result = json.loads(text, object_pairs_hook=_unique, parse_constant=_invalid, parse_float=_finite)
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        return result
    except (ValueError, RecursionError):
        raise CliError("INVALID_JSON", "Expected one UTF-8 JSON value with unique keys and finite numbers.") from None


def read_object(filename: str) -> dict:
    try:
        text = sys.stdin.read() if filename == "-" else Path(filename).read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        raise CliError("INPUT_UNREADABLE", "Cannot read UTF-8 JSON from the given file or stdin.") from None
    result = decode_json(text)
    if not isinstance(result, dict):
        raise CliError("INVALID_INPUT", "Expected one JSON object.")
    return result
