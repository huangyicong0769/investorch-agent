"""Observe selected RQAlpha settings after its modules have initialized."""

from enum import Enum

from rqalpha.const import INSTRUMENT_TYPE
from rqalpha.core.events import EVENT
from rqalpha.interface import AbstractMod
from rqalpha.mod.rqalpha_mod_sys_transaction_cost.deciders import ETFTransactionCostDecider, StockTransactionCostDecider

# Only report the named simulation settings. An engine config can also hold
# data service credentials, local paths and arbitrary third-party parameters.
_SETTINGS = {
    "sys_accounts": ("stock_t1", "dividend_reinvestment", "dividend_tax_enabled"),
    "sys_risk": ("validate_price",),
    "sys_simulation": (
        "matching_type",
        "price_limit",
        "volume_limit",
        "inactive_limit",
        "slippage_model",
        "slippage",
    ),
    "sys_transaction_cost": (
        "stock_min_commission",
        "cn_stock_min_commission",
        "stock_commission_multiplier",
        "tax_multiplier",
        "pit_tax",
    ),
}


def _settings(config):
    values = {"capital_gain_tax_rate": config.base.capital_gain_tax_rate}
    for module, fields in _SETTINGS.items():
        section = getattr(config.mod, module, None)
        for field in fields:
            value = getattr(section, field, None)
            if isinstance(value, Enum):
                value = value.value
            if value is None or isinstance(value, str | bool | int | float):
                values[field] = value
    return values


def _decider(env, instrument_type):
    try:
        return env.get_transaction_cost_decider(instrument_type)
    except KeyError:
        return None


def _stock_cost(decider):
    if type(decider) is not StockTransactionCostDecider:
        return None
    return {
        "commission_rate": decider.commission_rate,
        "commission_multiplier": decider.commission_multiplier,
        "min_commission": decider.min_commission,
        "tax_multiplier": decider.tax_multiplier,
    }


def _etf_cost(decider):
    if type(decider) is not ETFTransactionCostDecider:
        return None
    profiles = {"default": decider.default_profile, **decider.subtype_profiles}
    return {
        name: {"commission_rate": profile.commission_rate, "min_commission": profile.min_commission}
        for name, profile in profiles.items()
    }


class RuntimeObserver(AbstractMod):
    def __init__(self):
        # RQAlpha tears down every loaded module even when an earlier one fails to start.
        self.observed = None

    def start_up(self, env, mod_config):
        def observe(event):
            self.observed = {
                "observed_at": event.event_type.name,
                "start_date": env.config.base.start_date,
                "end_date": env.config.base.end_date,
                "config": _settings(env.config),
                "modules": {name: type(mod).__module__ for name, mod in env.mod_dict.items()},
                "stock_cost": _stock_cost(_decider(env, INSTRUMENT_TYPE.CS)),
                "etf_cost": _etf_cost(_decider(env, INSTRUMENT_TYPE.ETF)),
            }

        env.event_bus.add_listener(EVENT.POST_SYSTEM_INIT, observe)

    def tear_down(self, code, exception=None):
        return self.observed


def load_mod() -> RuntimeObserver:
    return RuntimeObserver()
