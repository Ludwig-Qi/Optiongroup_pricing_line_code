from __future__ import annotations

from typing import Any, List

from .contracts import BacktestResult, Context, PortfolioState


class BacktestEngine:
    def __init__(
        self,
        datastore: Any,
        l3_facade: Any,
        l4_facade: Any,
        lifecycle_chain: Any,
        risk_engine: Any,
        strategy: Any,
        execution_engine: Any,
        portfolio_book: Any,
        attribution_engine: Any,
    ):
        self.datastore = datastore
        self.l3_facade = l3_facade
        self.l4_facade = l4_facade
        self.lifecycle_chain = lifecycle_chain
        self.risk_engine = risk_engine
        self.strategy = strategy
        self.execution_engine = execution_engine
        self.portfolio_book = portfolio_book
        self.attribution_engine = attribution_engine

        self.portfolio_history: List[PortfolioState] = []
        self.risk_history: List[Any] = []
        self.trade_log: List[Any] = []
        self.attribution_history: List[Any] = []
        self.lifecycle_log: List[str] = []

    def run(self, initial_portfolio: PortfolioState) -> BacktestResult:
        portfolio = initial_portfolio
        timestamps = self.datastore.trading_calendar()

        for ts in timestamps:
            ts_str = str(ts)

            portfolio, lifecycle_logs = self.lifecycle_chain.handle_tick(ts_str, portfolio)
            self.lifecycle_log.extend(lifecycle_logs)

            market = self.datastore.get_market_snapshot(ts)

            l3_out = self.l3_facade.run_all(
                timestamp=ts_str,
                portfolio=portfolio,
                market=market,
            )

            l4_out = self.l4_facade.run_all(
                timestamp=ts_str,
                market=market,
                surface=l3_out["surface"],
                greeks=l3_out["greeks"],
            )

            risk_snapshot = self.risk_engine.post_trade_snapshot(
                timestamp=ts_str,
                portfolio=portfolio,
                market=market,
                greeks=l3_out["greeks"],
                scenario=l3_out["scenario"],
            )

            ctx = Context(
                timestamp=ts_str,
                market_snapshot=market,
                option_chain=l3_out["option_chain"],
                vol_surface=l3_out["surface"],
                greeks_snapshot=l3_out["greeks"],
                scenario_cube=l3_out["scenario"],
                factor_snapshot=l4_out["factors"],
                signal_snapshot=l4_out["signals"],
                risk_snapshot=risk_snapshot,
                trace=[],
            )

            decision = self.strategy.step(ctx, portfolio)

            pre_trade_risk = self.risk_engine.pre_trade_check(
                timestamp=ts_str,
                portfolio=portfolio,
                proposed_orders=decision.order_proposals,
                market=market,
                greeks=l3_out["greeks"],
                scenario=l3_out["scenario"],
            )

            approved_orders = []
            if pre_trade_risk.approval_decision == "approve":
                approved_orders = decision.order_proposals

            fills, diagnostics = self.execution_engine.execute(
                timestamp=ts_str,
                orders=approved_orders,
                market=market,
            )

            if diagnostics:
                self.lifecycle_log.extend(diagnostics)

            portfolio_before = portfolio
            portfolio = self.portfolio_book.apply_fills(portfolio, fills, market)
            portfolio.timestamp = ts_str

            attr = self.attribution_engine.run(
                timestamp=ts_str,
                portfolio_before=portfolio_before,
                portfolio_after=portfolio,
                fills=fills,
                lifecycle_logs=lifecycle_logs,
            )

            self.portfolio_history.append(portfolio)
            self.risk_history.append(risk_snapshot)
            self.trade_log.extend(fills)
            self.attribution_history.append(attr)

        return BacktestResult(
            portfolio_history=self.portfolio_history,
            risk_history=self.risk_history,
            trade_log=self.trade_log,
            attribution_history=self.attribution_history,
            lifecycle_log=self.lifecycle_log,
        )
