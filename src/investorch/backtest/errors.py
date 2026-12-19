"""Expected backtest failures that can be explained to the user."""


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
