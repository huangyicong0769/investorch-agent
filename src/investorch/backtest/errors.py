"""Expected backtest failures that can be explained to the user."""

import re

ENGINE_CAUSE = "RQAlpha cause: "


class BacktestDataError(RuntimeError):
    """A required local data source is unavailable or fails its contract."""


class BacktestStrategyError(RuntimeError):
    """A user strategy failed with a bounded, source-relative diagnostic."""


def unwrap_backtest_error(error: Exception) -> Exception:
    """Return the underlying cause without rendering RQAlpha's frame locals."""
    import sys

    if "rqalpha.utils.exception" in sys.modules:
        from rqalpha.utils.exception import CustomException

        if isinstance(error, CustomException) and isinstance(error.error.exc_val, Exception):
            return error.error.exc_val
    return error


def safe_message(message: str, secrets: list[str]) -> str:
    """Bound an engine or strategy diagnostic and remove configured secrets and absolute paths."""
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            message = message.replace(secret, "<redacted>")
    message = re.sub(r"([\"'])(?:[A-Za-z]:[\\/]|/|\\\\|~/).*?\1", "<path>", message)
    message = re.sub(r"(?:[A-Za-z]:[\\/]|(?<!\w)/|\\\\|~/)[^\"'<>|,;)}\]\r\n]+", "<path>", message)
    message = "".join(char for char in message if char in "\n\t" or ord(char) >= 32)
    return " ".join(message.split())[:1000]
