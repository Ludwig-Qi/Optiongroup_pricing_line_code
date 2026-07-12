from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional
import uuid

class AssetType(str, Enum):
    FUTURE = "future"; CALL_OPTION = "call_option"; PUT_OPTION = "put_option"; EQUITY = "equity"

class OrderSide(str, Enum):
    BUY = "BUY"; SELL = "SELL"

class OrderType(str, Enum):
    MARKET = "MARKET"; LIMIT = "LIMIT"

class OrderStatus(str, Enum):
    PENDING = "PENDING"; APPROVED = "APPROVED"; REJECTED = "REJECTED"; FILLED = "FILLED"; PARTIALLY_FILLED = "PARTIALLY_FILLED"

class EventType(str, Enum):
    EXPIRATION = "EXPIRATION"; EXERCISE = "EXERCISE"; ASSIGNMENT = "ASSIGNMENT"; SETTLEMENT = "SETTLEMENT"; ADJUSTMENT = "ADJUSTMENT"; ROLL_REMINDER = "ROLL_REMINDER"

class SettlementType(str, Enum):
    CASH = "CASH"; PHYSICAL = "PHYSICAL"

class ExerciseStyle(str, Enum):
    AMERICAN = "AMERICAN"; EUROPEAN = "EUROPEAN"

@dataclass(frozen=True)
class InstrumentBar:
    instrument_id: int; symbol: str; datetime: str; open: Optional[float] = None; high: Optional[float] = None; low: Optional[float] = None; close: Optional[float] = None; volume: float = 0.0; bid_px: Optional[float] = None; ask_px: Optional[float] = None; mid_px: Optional[float] = None; spread_px: Optional[float] = None; last_trade_price: Optional[float] = None; extra: Dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class OptionQuote:
    instrument_id: int; symbol: str; underlying_id: Optional[int] = None; option_type: str = "put"; strike: Optional[float] = None; expiration: Optional[str] = None; multiplier: Optional[float] = None; bid_px: Optional[float] = None; ask_px: Optional[float] = None; mid_px: Optional[float] = None; last_trade_price: Optional[float] = None; volume: float = 0.0; extra: Dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class MarketSnapshot:
    timestamp: str; futures_bars: Dict[int, InstrumentBar] = field(default_factory=dict); options_quotes: Dict[int, OptionQuote] = field(default_factory=dict)

@dataclass(frozen=True)
class OptionChainSnapshot:
    timestamp: str; by_underlier: Dict[int, List[OptionQuote]] = field(default_factory=dict)

@dataclass(frozen=True)
class VolSurfaceSnapshot:
    timestamp: str; surface_id: str = ""; surfaces: Dict[int, Any] = field(default_factory=dict); health_flag: str = "EMPTY"

@dataclass(frozen=True)
class PortfolioGreeksSnapshot:
    timestamp: str; by_instrument: Dict[int, Dict[str, float]] = field(default_factory=dict); by_underlier: Dict[int, Dict[str, float]] = field(default_factory=dict); health_flag: str = "EMPTY"

@dataclass(frozen=True)
class ScenarioCube:
    timestamp: str; by_scenario: Dict[str, Dict[str, float]] = field(default_factory=dict); health_flag: str = "EMPTY"

@dataclass(frozen=True)
class FactorSnapshot:
    timestamp: str; factors: Dict[str, Any] = field(default_factory=dict); health_flag: str = "EMPTY"

@dataclass(frozen=True)
class SignalSnapshot:
    timestamp: str; signals: Dict[str, Any] = field(default_factory=dict); health_flag: str = "EMPTY"

@dataclass
class Position:
    position_id: str = field(default_factory=lambda: str(uuid.uuid4())); instrument_id: int = 0; symbol: str = ""; quantity: int = 0; avg_price: float = 0.0; multiplier: float = 100.0; asset_type: str = "put_option"; strategy_id: str = ""; open_timestamp: str = ""; extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def notional(self) -> float:
        return self.avg_price * self.multiplier * abs(self.quantity)

@dataclass
class PortfolioState:
    timestamp: str = ""; cash: float = 0.0; positions: List[Position] = field(default_factory=list); realized_pnl: float = 0.0; unrealized_pnl: float = 0.0; margin_reserved: float = 0.0; alerts: List[str] = field(default_factory=list)

    @property
    def total_equity(self) -> float:
        return self.cash + self.unrealized_pnl

@dataclass
class Order:
    order_id: str = field(default_factory=lambda: str(uuid.uuid4())); strategy_id: str = ""; instrument_id: int = 0; side: str = "BUY"; quantity: int = 0; order_type: str = "MARKET"; price: Optional[float] = None; created_timestamp: str = ""; order_status: str = "PENDING"; multi_leg_order_id: Optional[str] = None; leg_id: Optional[str] = None; reason: str = ""; extra: Dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class ExitAction:
    position_id: str; instrument_id: int; close_quantity: int; reason: str = ""

@dataclass(frozen=True)
class HedgeAction:
    instrument_id: int; side: str; quantity: int; hedge_type: str = ""; reason: str = ""

@dataclass(frozen=True)
class StrategyDecision:
    intent_list: List[str] = field(default_factory=list); target_state: Any = None; order_proposals: List[Order] = field(default_factory=list); exit_actions: List[ExitAction] = field(default_factory=list); hedge_actions: List[HedgeAction] = field(default_factory=list); reasoning_trace: List[str] = field(default_factory=list)

@dataclass(frozen=True)
class Fill:
    order_id: str = ""; instrument_id: int = 0; side: str = "BUY"; quantity: int = 0; fill_price: float = 0.0; timestamp: str = ""; fee: float = 0.0; slippage: float = 0.0; extra: Dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class LifecycleEvent:
    event_id: str = field(default_factory=lambda: str(uuid.uuid4())); event_type: str = EventType.EXPIRATION.value; timestamp: str = ""; instrument_id: int = 0; settlement_price: Optional[float] = None; cash_flow: float = 0.0; position_before: Optional[Position] = None; position_after: Optional[Position] = None; reason: str = ""

@dataclass(frozen=True)
class LifecycleLog:
    timestamp: str; events: List[LifecycleEvent] = field(default_factory=list); total_cash_flow: float = 0.0

@dataclass(frozen=True)
class RiskSnapshot:
    timestamp: str; metrics: Dict[str, Any] = field(default_factory=dict); breaches: List[str] = field(default_factory=list); approval_decision: str = "approve"

@dataclass(frozen=True)
class Context:
    timestamp: str = ""; market_snapshot: Optional[MarketSnapshot] = None; option_chain: Optional[OptionChainSnapshot] = None; vol_surface: Optional[VolSurfaceSnapshot] = None; greeks_snapshot: Optional[PortfolioGreeksSnapshot] = None; scenario_cube: Optional[ScenarioCube] = None; factor_snapshot: Optional[FactorSnapshot] = None; signal_snapshot: Optional[SignalSnapshot] = None; risk_snapshot: Optional[RiskSnapshot] = None; portfolio: Optional[PortfolioState] = None; lifecycle_log: Optional[LifecycleLog] = None; trace: List[str] = field(default_factory=list)

@dataclass
class BacktestResult:
    portfolio_history: List[PortfolioState] = field(default_factory=list); risk_history: List[RiskSnapshot] = field(default_factory=list); trade_log: List[Fill] = field(default_factory=list); attribution_history: List[Dict[str, Any]] = field(default_factory=list); lifecycle_logs: List[LifecycleLog] = field(default_factory=list); day_log_history: List[Dict[str, Any]] = field(default_factory=list); metrics: Dict[str, Any] = field(default_factory=dict); initial_equity: float = 0.0

@dataclass
class EngineConfig:
    initial_cash: float = 10_000_000.0; data_futures_dir: str = ""; data_options_dir: str = ""; strategy_name: str = "default_strategy"; risk_free_rate: float = 0.03; use_svi_calibration: bool = True; trade_frequency: str = "daily"; commission_per_contract: float = 1.0; commission_multiplier: bool = True; slippage_bps: float = 0.0; max_delta_exposure: float = float("inf"); max_vega_exposure: float = float("inf"); max_position_per_underlying: int = 100; margin_buffer: float = 1.1; multi_leg_fill: str = "leg_by_leg"; l3_impl: str = "real"; l4_impl: str = "minimal"; l3_strike_band: float = 0.25; market_timezone: str = "America/Chicago"; enable_attribution: bool = False
