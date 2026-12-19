"""Low-level RQAlpha helpers, loaded only when used."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .bundle import inspect_rqalpha_bundle
    from .runner import run_backtest

__all__ = ["inspect_rqalpha_bundle", "run_backtest"]


def __getattr__(name: str):
    if name == "inspect_rqalpha_bundle":
        from .bundle import inspect_rqalpha_bundle

        return inspect_rqalpha_bundle
    if name == "run_backtest":
        from .runner import run_backtest

        return run_backtest
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
