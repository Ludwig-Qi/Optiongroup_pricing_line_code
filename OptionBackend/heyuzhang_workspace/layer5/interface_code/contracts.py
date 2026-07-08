from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class InstrumentBar:
    instrument_id: int
    symbol: str
    datetime: str
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: Optional[float]
    volume: float
    bid_px: Optional[float]
    ask_px: Optional[float]
    mid_px: Optional[float]
    spread_px: Optional[float]
    last_trade_price: Optional[float]
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OptionQuote:
    instrument_id: int
    symbol: str
    underlying_id: Optional[int]
    option_type: str
    strike: Optional[float]
    expiration: Optional[str]
    multiplier: Optional[float]
    bid_px: Optional[float]
    ask_px: Optional[float]
    mid_px: Optional[float]
    last_trade_price: Optional[float]
    volume: float
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MarketSnapshot:
    timestamp: str
    futures_bars: Dict[int, InstrumentBar]
    options_quotes: Dict[int, OptionQuote]


@dataclass(frozen=True)
class OptionChainSnapshot:
    timestamp: str
    by_underlier: Dict[int, List[OptionQuote]]


@dataclass(frozen=True)
class VolSurfaceSnapshot:
    timestamp: str
    surface_id: str
    surfaces: Dict[int, Any]
    health_flag: str


@dataclass(frozen=True)
class GreeksSnapshot:
    timestamp: str
    by_instrument: Dict[int, Dict[str, float]]
    by_underlier: Dict[int, Dict[str, float]]
    health_flag: str


@dataclass(frozen=True)
class ScenarioCube:
    timestamp: str
    by_scenario: Dict[str, Dict[str, float]]
    health_flag: str


@dataclass(frozen=True)
class FactorSnapshot:
    timestamp: str
    factors: Dict[str, Any]
    health_flag: str


@dataclass(frozen=True)
class SignalSnapshot:
    timestamp: str
    signals: Dict[str, Any]
    health_flag: str


@dataclass
class Position:
    instrument_id: int
    symbol: str
    quantity: int
    avg_price: float
    asset_type: str
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PortfolioState:
    timestamp: str
    cash: float
    positions: List[Position]
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    margin_reserved: float = 0.0
    alerts: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class RiskSnapshot:
    timestamp: str
    metrics: Dict[str, Any]
    breaches: List[str]
    approval_decision: str


@dataclass(frozen=True)
class Context:
    timestamp: str
    market_snapshot: MarketSnapshot
    option_chain: OptionChainSnapshot
    vol_surface: VolSurfaceSnapshot
    greeks_snapshot: GreeksSnapshot
    scenario_cube: ScenarioCube
    factor_snapshot: FactorSnapshot
    signal_snapshot: SignalSnapshot
    risk_snapshot: Optional[RiskSnapshot]
    trace: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class OrderProposal:
    instrument_id: int
    side: str
    quantity: int
    order_type: str
    price: Optional[float] = None
    reason: str = ""


@dataclass(frozen=True)
class StrategyDecision:
    intent_list: List[str]
    target_state: Any
    order_proposals: List[OrderProposal]
    reasoning_trace: List[str]


@dataclass(frozen=True)
class Fill:
    instrument_id: int
    side: str
    quantity: int
    fill_price: float
    timestamp: str
    fee: float = 0.0
    slippage: float = 0.0


@dataclass(frozen=True)
class BacktestResult:
    portfolio_history: List[PortfolioState]
    risk_history: List[RiskSnapshot]
    trade_log: List[Fill]
    attribution_history: List[Dict[str, Any]]
    lifecycle_log: List[str]
