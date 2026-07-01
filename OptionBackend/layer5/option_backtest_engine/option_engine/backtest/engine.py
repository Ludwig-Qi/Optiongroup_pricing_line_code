from __future__ import annotations
import copy, logging
from typing import Any, Dict, List, Optional
from ..domain.models import (BacktestResult, Context, EngineConfig, Fill, LifecycleLog, MarketSnapshot, OptionChainSnapshot, Order, OrderSide, PortfolioGreeksSnapshot, PortfolioState, Position, RiskSnapshot, ScenarioCube, SignalSnapshot, StrategyDecision, VolSurfaceSnapshot)
from ..data.market_data import MarketDataPortal, OptionChainBuilder
from .clock import BacktestClock
from .lifecycle import LifecycleEngine
from .state import BacktestState
from ..strategy.engine import StrategyEngine
from ..execution.engine import ExecutionEngine
from ..execution.fill_model import FillModel
from ..execution.cost_model import CostModel
from ..risk.engine import RiskEngine
from ..attribution.engine import AttributionEngine

logger = logging.getLogger(__name__)

class PortfolioBook:
    def apply_fills(self, portfolio, fills, market):
        positions = {p.instrument_id: p for p in portfolio.positions}
        cash, rpnl = portfolio.cash, portfolio.realized_pnl
        for fill in fills:
            mult = self._mult(fill.instrument_id, market)
            notional = fill.fill_price * mult * fill.quantity
            if fill.side == OrderSide.BUY.value: cash = cash - notional - fill.fee
            else: cash = cash + notional - fill.fee
            sq = fill.quantity if fill.side == OrderSide.BUY.value else -fill.quantity
            ex = positions.get(fill.instrument_id)
            if ex is None:
                positions[fill.instrument_id] = Position(instrument_id=fill.instrument_id, symbol=str(fill.instrument_id), quantity=sq, avg_price=fill.fill_price, multiplier=mult, asset_type="put_option", open_timestamp=fill.timestamp)
            else:
                nq = ex.quantity + sq
                if nq == 0:
                    oc = ex.avg_price * mult * abs(ex.quantity)
                    cv = fill.fill_price * mult * fill.quantity
                    rpnl += (cv - oc) if ex.quantity > 0 else (-cv + oc)
                    del positions[fill.instrument_id]
                else:
                    tc = abs(ex.quantity)*ex.avg_price; nc = abs(sq)*fill.fill_price
                    na = (tc+nc)/abs(nq) if nq else 0
                    positions[fill.instrument_id] = Position(instrument_id=ex.instrument_id, symbol=ex.symbol, quantity=nq, avg_price=na, multiplier=mult, asset_type=ex.asset_type, strategy_id=ex.strategy_id, open_timestamp=ex.open_timestamp)
        ur = 0.0
        for p in positions.values():
            q = market.options_quotes.get(p.instrument_id)
            if q is None:
                continue
            mp = q.mid_px or ((q.bid_px + q.ask_px) / 2 if q.bid_px and q.ask_px else 0)
            if mp > 0:
                ur += (mp - p.avg_price) * p.multiplier * p.quantity
        return PortfolioState(timestamp=portfolio.timestamp, cash=cash, positions=list(positions.values()), realized_pnl=rpnl, unrealized_pnl=ur)

    @staticmethod
    def _mult(iid, market):
        q = market.options_quotes.get(iid)
        if q and q.multiplier: return q.multiplier
        b = market.futures_bars.get(iid)
        if b: return b.extra.get("contract_multiplier", 100.0)
        return 100.0

class L3Facade:
    def __init__(self, risk_free_rate=0.03, impl="minimal"):
        self.chain_builder = OptionChainBuilder(); self.impl = impl
        if impl == "minimal":
            from ..pricing.l3_minimal import VolSurfaceMinimal, GreeksMinimal, ScenarioMinimal
            self._vol = VolSurfaceMinimal(risk_free_rate=risk_free_rate)
            self._gr = GreeksMinimal(risk_free_rate=risk_free_rate)
            self._sc = ScenarioMinimal(risk_free_rate=risk_free_rate)
        else: self._vol = self._gr = self._sc = None

    def run_all(self, timestamp, portfolio, market):
        chain = self.chain_builder.build(market)
        if self.impl == "minimal" and self._vol:
            sf = self._vol.run(timestamp, chain, market)
            gr = self._gr.run(timestamp, portfolio, market, sf)
            sc = self._sc.run(timestamp, portfolio, market, sf)
        else:
            sf = VolSurfaceSnapshot(timestamp=timestamp, health_flag="PLACEHOLDER")
            gr = PortfolioGreeksSnapshot(timestamp=timestamp, health_flag="PLACEHOLDER")
            sc = ScenarioCube(timestamp=timestamp, health_flag="PLACEHOLDER")
        return {"option_chain": chain, "surface": sf, "greeks": gr, "scenario": sc}

class L4Facade:
    def __init__(self, impl="minimal"):
        self.impl = impl
        if impl == "minimal":
            from ..pricing.l4_minimal import FactorEngineMinimal, SignalEngineMinimal
            self._fac = FactorEngineMinimal(rv_window=20); self._sig = SignalEngineMinimal(enter=0.03)
        else: self._fac = self._sig = None

    def run_all(self, timestamp, market, surface, greeks):
        if self.impl == "minimal" and self._fac:
            fa = self._fac.run(timestamp, surface, market, greeks)
            si = self._sig.run(timestamp, fa, market)
        else:
            from ..domain.models import FactorSnapshot, SignalSnapshot
            fa = FactorSnapshot(timestamp=timestamp, health_flag="PLACEHOLDER")
            si = SignalSnapshot(timestamp=timestamp, health_flag="PLACEHOLDER")
        return {"factors": fa, "signals": si}

class BacktestEngine:
    def __init__(self, config: EngineConfig, data_portal: MarketDataPortal, strategy_engine: StrategyEngine):
        self.config = config; self.data_portal = data_portal; self.strategy_engine = strategy_engine
        self.lifecycle = LifecycleEngine()
        self.risk_engine = RiskEngine({"max_delta_exposure": config.max_delta_exposure, "max_vega_exposure": config.max_vega_exposure, "max_position_per_underlying": config.max_position_per_underlying, "margin_buffer": config.margin_buffer})
        self.l3_facade = L3Facade(risk_free_rate=config.risk_free_rate, impl=config.l3_impl)
        self.l4_facade = L4Facade(impl=config.l4_impl)
        self.execution = ExecutionEngine(fill_model=FillModel(), cost_model=CostModel(commission_per_contract=config.commission_per_contract, slippage_bps=config.slippage_bps))
        self.multi_leg_mode = getattr(config, "multi_leg_fill", "leg_by_leg")
        self.portfolio_book = PortfolioBook()
        self.attribution = AttributionEngine()
        self.state = BacktestState()

    def run(self):
        ts_list = self.data_portal.trading_calendar()
        clock = BacktestClock(ts_list)
        portfolio = PortfolioState(timestamp=clock.now() or "", cash=self.config.initial_cash)
        logger.info("Backtest: %d ticks, cash=%s", len(clock), f"{self.config.initial_cash:,.0f}")
        for ts in clock:
            ts_str = str(ts)
            try: self._run_tick(ts_str, portfolio)
            except Exception as e: logger.error("tick %s error: %s", ts_str, e, exc_info=True)
        result = self.state.to_result()
        result.metrics = self.attribution.finalize(result.attribution_history)
        logger.info("Finished: %d ticks, %d fills", self.state.total_ticks, self.state.total_fills)
        return result

    def _run_tick(self, ts, portfolio):
        market = self.data_portal.get_market_snapshot(ts)
        ll = self.lifecycle.handle(ts, portfolio, market)
        chain = self.data_portal.get_option_chain(market)
        l3 = self.l3_facade.run_all(ts, portfolio, market)
        l4 = self.l4_facade.run_all(ts, market, l3["surface"], l3["greeks"])
        risk_post = self.risk_engine.post_trade_refresh(ts, portfolio, market, l3["greeks"], l3["scenario"])
        ctx = Context(timestamp=ts, market_snapshot=market, option_chain=chain, vol_surface=l3["surface"], greeks_snapshot=l3["greeks"], scenario_cube=l3["scenario"], factor_snapshot=l4["factors"], signal_snapshot=l4["signals"], risk_snapshot=risk_post, portfolio=portfolio, lifecycle_log=ll)
        decision = self.strategy_engine.step(ctx, portfolio)
        approved, risk_pre = self.risk_engine.pre_trade_check(ts, portfolio, decision.order_proposals, market, l3["greeks"], l3["scenario"])
        fills, diag = self.execution.execute(approved, market, mode=self.multi_leg_mode)
        pb = copy.deepcopy(portfolio)
        portfolio = self.portfolio_book.apply_fills(portfolio, fills, market)
        portfolio.timestamp = ts
        attr = self.attribution.record(ts, pb, portfolio, fills, ll)
        self.state.save_snapshot(portfolio=portfolio, risk=risk_post, fills=fills, attribution=attr, lifecycle_log=ll, decision=decision, orders=decision.order_proposals)
