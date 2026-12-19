"""Strict business settings shared by local callers and validated per-run overrides."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

NonEmptyString = Annotated[str, Field(min_length=1, pattern=r"\S")]
PositiveInt = Annotated[int, Field(gt=0)]


def validate_number(value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("must be an int or float")
    return value


PositiveNumber = Annotated[float, Field(gt=0), BeforeValidator(validate_number)]
NonNegativeNumber = Annotated[float, Field(ge=0), BeforeValidator(validate_number)]
SlippageRatio = Annotated[float, Field(ge=0, lt=1), BeforeValidator(validate_number)]
BacktestMatchingType = Literal["current_bar"]
BacktestSlippageModel = Literal["PriceRatioSlippage"]


def hot(default: Any, **kwargs: Any) -> Any:
    return Field(default, json_schema_extra={"apply_mode": "hot"}, **kwargs)


def restart(default: Any, **kwargs: Any) -> Any:
    return Field(default, json_schema_extra={"apply_mode": "restart_required"}, **kwargs)


class ConfigSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False, validate_default=True)


class PathsConfig(ConfigSection):
    workspace: NonEmptyString = restart("workspace")
    state: NonEmptyString = restart("state")


class BacktestRuntimeConfig(ConfigSection):
    """Simulation defaults, also used as an immutable effective run snapshot."""

    model_config = ConfigDict(frozen=True)

    stock_t1: bool = hot(True)
    dividend_reinvestment: bool = hot(False)
    dividend_tax_enabled: bool = hot(True)
    capital_gain_tax_rate: NonNegativeNumber = hot(0.0)
    validate_price: bool = hot(True)
    matching_type: BacktestMatchingType = hot("current_bar")
    price_limit: bool = hot(True)
    volume_limit: bool = hot(True)
    inactive_limit: bool = hot(True)
    slippage_model: BacktestSlippageModel = hot("PriceRatioSlippage")
    slippage: SlippageRatio = hot(0.0)
    stock_min_commission: NonNegativeNumber = hot(5.0)
    stock_commission_multiplier: NonNegativeNumber = hot(1.0)
    tax_multiplier: NonNegativeNumber = hot(1.0)
    pit_tax: bool = hot(True)


class BacktestConfig(BacktestRuntimeConfig):
    use_cnequity: bool = restart(False)
    rqalpha_bundle_dir: NonEmptyString = restart(".rqalpha/bundle")
    artifact_dir: NonEmptyString = hot("backtests")
    default_initial_cash: PositiveNumber = hot(1000000.0)
    inspect_max_symbols: PositiveInt = hot(1000)
    max_log_preview_chars: PositiveInt = hot(32768)


class PortfolioToolsConfig(ConfigSection):
    default_ledger_limit: PositiveInt = hot(200)
    max_ledger_limit: PositiveInt = hot(1000)

    @model_validator(mode="after")
    def validate_ledger_limits(self) -> Self:
        if self.default_ledger_limit > self.max_ledger_limit:
            raise ValueError("portfolio_tools.default_ledger_limit must be <= portfolio_tools.max_ledger_limit")
        return self


class CNEquityConfig(ConfigSection):
    config_path: NonEmptyString = restart("configs/cnequity.toml")


class BusinessConfig(ConfigSection):
    paths: PathsConfig = Field(default_factory=PathsConfig)
    backtest: BacktestConfig = Field(default_factory=BacktestConfig)
    portfolio_tools: PortfolioToolsConfig = Field(default_factory=PortfolioToolsConfig)
    cnequity: CNEquityConfig = Field(default_factory=CNEquityConfig)


def resolve_under_root(root: Path, value: str, key: str) -> Path:
    relative = Path(value).expanduser()
    if relative.is_absolute():
        raise ValueError(f"{key} must be relative to paths.root")
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"{key} escapes paths.root")
    return resolved
