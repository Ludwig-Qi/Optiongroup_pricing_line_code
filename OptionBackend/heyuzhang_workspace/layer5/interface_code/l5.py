from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

from .contracts import (
    BacktestResult,
    Context,
    Fill,
    MarketSnapshot,
    OrderProposal,
    PortfolioState,
    Position,
    RiskSnapshot,
    ScenarioCube,
    StrategyDecision,
)


class LifecycleHandlerChain:
    def __init__(self, handlers: Iterable[Any] | None = None):
        self.handlers = list(handlers or [])

    def handle_tick(
        self,
        timestamp: str,
        portfolio: PortfolioState,
        ctx: Context | None = None,
    ) -> Tuple[PortfolioState, List[str]]:
        lifecycle_logs: List[str] = []
        current = portfolio
        for handler in self.handlers:
            current, logs = handler.handle(timestamp, current, ctx)
            lifecycle_logs.extend(logs)
        return current, lifecycle_logs


class RiskEngine:
    def __init__(self, config: Dict[str, Any] | None = None):
        self.config = config or {}

    def post_trade_snapshot(
        self,
        timestamp: str,
        portfolio: PortfolioState,
        market: MarketSnapshot,
        greeks: Any,
        scenario: ScenarioCube,
    ) -> RiskSnapshot:
        return RiskSnapshot(
            timestamp=timestamp,
            metrics={
                "position_count": len(portfolio.positions),
                "cash": portfolio.cash,
                "margin_reserved": portfolio.margin_reserved,
            },
            breaches=[],
            approval_decision="approve",
        )

    def pre_trade_check(
        self,
        timestamp: str,
        portfolio: PortfolioState,
        proposed_orders: List[OrderProposal],
        market: MarketSnapshot,
        greeks: Any,
        scenario: ScenarioCube,
    ) -> RiskSnapshot:
        return RiskSnapshot(
            timestamp=timestamp,
            metrics={"proposed_order_count": len(proposed_orders)},
            breaches=[],
            approval_decision="approve",
        )


class Strategy:
    def __init__(self, name: str = "noop_strategy"):
        self.name = name

    def step(self, ctx: Context, portfolio: PortfolioState) -> StrategyDecision:
        return StrategyDecision(
            intent_list=[],
            target_state=None,
            order_proposals=[],
            reasoning_trace=[f"{ctx.timestamp}: no-op strategy"],
        )


class ExecutionEngine:
    def __init__(self, config: Dict[str, Any] | None = None):
        self.config = config or {}

    def execute(
        self,
        timestamp: str,
        orders: List[OrderProposal],
        market: MarketSnapshot,
    ) -> Tuple[List[Fill], List[str]]:
        fills: List[Fill] = []
        diagnostics: List[str] = []

        for order in orders:
            px = self._resolve_fill_price(order, market)
            if px is None:
                diagnostics.append(f"reject: no price for {order.instrument_id}")
                continue

            fills.append(
                Fill(
                    instrument_id=order.instrument_id,
                    side=order.side,
                    quantity=order.quantity,
                    fill_price=px,
                    timestamp=timestamp,
                    fee=0.0,
                    slippage=0.0,
                )
            )

        return fills, diagnostics

    def _resolve_fill_price(
        self,
        order: OrderProposal,
        market: MarketSnapshot,
    ) -> float | None:
        if order.instrument_id in market.options_quotes:
            quote = market.options_quotes[order.instrument_id]
            return quote.ask_px if order.side == "BUY" else quote.bid_px
        if order.instrument_id in market.futures_bars:
            bar = market.futures_bars[order.instrument_id]
            return bar.ask_px if order.side == "BUY" else bar.bid_px
        return None


class PortfolioBook:
    def apply_fills(
        self,
        portfolio: PortfolioState,
        fills: List[Fill],
        market: MarketSnapshot,
    ) -> PortfolioState:
        positions = {p.instrument_id: p for p in portfolio.positions}
        cash = portfolio.cash
        realized_pnl = portfolio.realized_pnl

        for fill in fills:
            signed_qty = fill.quantity if fill.side == "BUY" else -fill.quantity
            notional = fill.fill_price * fill.quantity
            cash = cash - notional if fill.side == "BUY" else cash + notional

            if fill.instrument_id not in positions:
                positions[fill.instrument_id] = Position(
                    instrument_id=fill.instrument_id,
                    symbol=str(fill.instrument_id),
                    quantity=signed_qty,
                    avg_price=fill.fill_price,
                    asset_type="unknown",
                )
                continue

            old = positions[fill.instrument_id]
            new_qty = old.quantity + signed_qty
            if new_qty == 0:
                del positions[fill.instrument_id]
            else:
                positions[fill.instrument_id] = Position(
                    instrument_id=old.instrument_id,
                    symbol=old.symbol,
                    quantity=new_qty,
                    avg_price=fill.fill_price,
                    asset_type=old.asset_type,
                    extra=old.extra,
                )

        return PortfolioState(
            timestamp=portfolio.timestamp,
            cash=cash,
            positions=list(positions.values()),
            realized_pnl=realized_pnl,
            unrealized_pnl=self._mark_to_market(list(positions.values()), market),
            margin_reserved=portfolio.margin_reserved,
            alerts=portfolio.alerts,
        )

    def _mark_to_market(self, positions: List[Position], market: MarketSnapshot) -> float:
        return 0.0


class AttributionEngine:
    def run(
        self,
        timestamp: str,
        portfolio_before: PortfolioState,
        portfolio_after: PortfolioState,
        fills: List[Fill],
        lifecycle_logs: List[str],
    ) -> Dict[str, Any]:
        return {
            "timestamp": timestamp,
            "existing_position_pnl": 0.0,
            "trade_pnl": 0.0,
            "lifecycle_pnl": 0.0,
            "residual": 0.0,
        }
