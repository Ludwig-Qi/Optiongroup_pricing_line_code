from __future__ import annotations
import copy, logging
from typing import Any, Dict, List, Optional
from ..domain.models import (AssetType, BacktestResult, Context, EngineConfig, Fill, HedgeAction, LifecycleLog, MarketSnapshot, OptionChainSnapshot, Order, OrderSide, OrderType, PortfolioGreeksSnapshot, PortfolioState, Position, RiskSnapshot, ScenarioCube, SignalSnapshot, StrategyDecision, VolSurfaceSnapshot)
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
                positions[fill.instrument_id] = Position(instrument_id=fill.instrument_id, symbol=self._symbol(fill.instrument_id, market), quantity=sq, avg_price=fill.fill_price, multiplier=mult, asset_type=self._asset_type(fill.instrument_id, market), open_timestamp=fill.timestamp)
            else:
                same_side = (ex.quantity > 0 and sq > 0) or (ex.quantity < 0 and sq < 0)
                if same_side:
                    nq = ex.quantity + sq
                    na = (abs(ex.quantity) * ex.avg_price + abs(sq) * fill.fill_price) / abs(nq)
                    positions[fill.instrument_id] = Position(instrument_id=ex.instrument_id, symbol=ex.symbol, quantity=nq, avg_price=na, multiplier=mult, asset_type=ex.asset_type, strategy_id=ex.strategy_id, open_timestamp=ex.open_timestamp, extra=ex.extra)
                    continue

                close_qty = min(abs(ex.quantity), abs(sq))
                if ex.quantity > 0:
                    rpnl += (fill.fill_price - ex.avg_price) * mult * close_qty
                else:
                    rpnl += (ex.avg_price - fill.fill_price) * mult * close_qty

                remaining_existing = abs(ex.quantity) - close_qty
                remaining_new = abs(sq) - close_qty
                if remaining_existing > 0:
                    positions[fill.instrument_id] = Position(instrument_id=ex.instrument_id, symbol=ex.symbol, quantity=(1 if ex.quantity > 0 else -1) * remaining_existing, avg_price=ex.avg_price, multiplier=mult, asset_type=ex.asset_type, strategy_id=ex.strategy_id, open_timestamp=ex.open_timestamp, extra=ex.extra)
                elif remaining_new > 0:
                    positions[fill.instrument_id] = Position(instrument_id=ex.instrument_id, symbol=ex.symbol, quantity=(1 if sq > 0 else -1) * remaining_new, avg_price=fill.fill_price, multiplier=mult, asset_type=self._asset_type(fill.instrument_id, market), strategy_id=ex.strategy_id, open_timestamp=fill.timestamp, extra=ex.extra)
                else:
                    del positions[fill.instrument_id]
        market_value = 0.0
        for p in positions.values():
            q = market.options_quotes.get(p.instrument_id)
            b = market.futures_bars.get(p.instrument_id)
            mp = None
            if q is not None:
                mp = q.mid_px or ((q.bid_px + q.ask_px) / 2 if q.bid_px and q.ask_px else 0)
            elif b is not None:
                mp = b.mid_px or b.close or b.last_trade_price or ((b.bid_px + b.ask_px) / 2 if b.bid_px and b.ask_px else 0)
            if mp is not None and mp > 0:
                market_value += mp * p.multiplier * p.quantity
        return PortfolioState(timestamp=portfolio.timestamp, cash=cash, positions=list(positions.values()), realized_pnl=rpnl, unrealized_pnl=market_value)

    @staticmethod
    def _mult(iid, market):
        """获取合约乘数。直接使用原始数据值，上游数据修复后即正确。"""
        q = market.options_quotes.get(iid)
        if q and q.multiplier: return q.multiplier
        b = market.futures_bars.get(iid)
        if b: return b.extra.get("contract_multiplier", 1.0)
        return 1.0

    @staticmethod
    def _symbol(iid, market):
        q = market.options_quotes.get(iid)
        if q: return q.symbol
        b = market.futures_bars.get(iid)
        if b: return b.symbol
        return str(iid)

    @staticmethod
    def _asset_type(iid, market):
        q = market.options_quotes.get(iid)
        if q:
            return AssetType.CALL_OPTION.value if q.option_type.lower().startswith("c") else AssetType.PUT_OPTION.value
        if iid in market.futures_bars:
            return AssetType.FUTURE.value
        return ""

class L3Facade:
    """Layer5-facing L3 facade.

    The "real" path delegates all Layer3 calls to a Layer5-owned adapter. The
    adapter translates Layer5 snapshots into Layer3 inputs without modifying
    Layer3 source code or monkey patching global functions.
    """

    def __init__(self, risk_free_rate=0.03, impl="real", strike_band=0.05, market_timezone="America/Chicago"):
        self.chain_builder = OptionChainBuilder()
        self.impl = impl
        self.r = risk_free_rate
        self.strike_band = strike_band
        self.market_timezone = market_timezone
        from ..pricing.l3_minimal import ScenarioMinimal
        self._sc = ScenarioMinimal(risk_free_rate=risk_free_rate)
        self._adapter = None
        self._last_surface_obj = None
        self._last_surface_health = None

    def _init_real(self):
        if self._adapter is not None:
            return
        from ..integrations.layer3_adapter import Layer3Adapter
        self._adapter = Layer3Adapter(risk_free_rate=self.r, market_timezone=self.market_timezone)

    def run_all(self, timestamp, portfolio, market):
        chain = self.chain_builder.build(market)
        if self.impl != "real":
            sf = VolSurfaceSnapshot(timestamp=timestamp, health_flag="DEMO_MINIMAL")
            gr = PortfolioGreeksSnapshot(timestamp=timestamp, health_flag="DEMO_MINIMAL")
            sc = ScenarioCube(timestamp=timestamp, health_flag="DEMO_MINIMAL")
            return {"option_chain": chain, "surface": sf, "greeks": gr, "scenario": sc}

        self._init_real()
        used_stale_surface = False
        try:
            surface_obj = self._adapter.fit_surface(timestamp, market)
            self._last_surface_obj = surface_obj
            self._last_surface_health = getattr(surface_obj, "health_flag", "SVI_SURFACE")
        except Exception as exc:
            from ..integrations.layer3_adapter import InsufficientLayer3Data
            if not isinstance(exc, InsufficientLayer3Data) or self._last_surface_obj is None:
                raise
            surface_obj = self._last_surface_obj
            used_stale_surface = True
        surface_health = getattr(surface_obj, "health_flag", "SVI_SURFACE")
        if used_stale_surface:
            surface_health = f"STALE_{self._last_surface_health or surface_health}"
        sf = VolSurfaceSnapshot(timestamp=timestamp, surface_id=f"svi-{timestamp}", surfaces=surface_obj, health_flag=surface_health)
        by_inst, by_uid = self._adapter.portfolio_greeks(timestamp, portfolio, market, surface_obj)
        gr = PortfolioGreeksSnapshot(timestamp=timestamp, by_instrument=by_inst, by_underlier=by_uid, health_flag="LAYER3_GREEKS")
        sc = self._sc.run(timestamp, portfolio, market, sf)
        return {"option_chain": chain, "surface": sf, "greeks": gr, "scenario": sc}

    def attach_order_greeks(self, timestamp, orders, market, surface):
        if self.impl != "real" or not orders:
            return
        self._init_real()
        by_inst, _ = self._adapter.order_greeks(timestamp, orders, market, surface.surfaces)
        for order in orders:
            if order.instrument_id in by_inst:
                order.extra["greeks"] = by_inst[order.instrument_id]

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
        self.lifecycle = LifecycleEngine(market_timezone=config.market_timezone)
        self.risk_engine = RiskEngine({"max_delta_exposure": config.max_delta_exposure, "max_vega_exposure": config.max_vega_exposure, "max_position_per_underlying": config.max_position_per_underlying, "margin_buffer": config.margin_buffer})
        self.l3_facade = L3Facade(risk_free_rate=config.risk_free_rate, impl=config.l3_impl, strike_band=getattr(config, "l3_strike_band", 0.05), market_timezone=config.market_timezone)
        self.l4_facade = L4Facade(impl=config.l4_impl)
        self.execution = ExecutionEngine(fill_model=FillModel(), cost_model=CostModel(commission_per_contract=config.commission_per_contract, slippage_bps=config.slippage_bps, commission_multiplier=config.commission_multiplier))
        self.multi_leg_mode = getattr(config, "multi_leg_fill", "leg_by_leg")
        self.portfolio_book = PortfolioBook()
        self.attribution = AttributionEngine()
        self.state = BacktestState(initial_equity=config.initial_cash)

    def run(self):
        ts_list = self.data_portal.trading_calendar()
        clock = BacktestClock(ts_list)
        portfolio = PortfolioState(timestamp=clock.now() or "", cash=self.config.initial_cash)
        logger.info("Backtest: %d ticks, cash=%s", len(clock), f"{self.config.initial_cash:,.0f}")
        for ts in clock:
            ts_str = str(ts)
            portfolio = self._run_tick(ts_str, portfolio)
        result = self.state.to_result()
        if self.config.enable_attribution:
            result.metrics = self.attribution.finalize(result.attribution_history)
        logger.info("Finished: %d ticks, %d fills", self.state.total_ticks, self.state.total_fills)
        return result

    def _run_tick(self, ts, portfolio):
        market = self.data_portal.get_market_snapshot(ts)
        ll = self.lifecycle.handle(ts, portfolio, market)
        chain = self.data_portal.get_option_chain(market)
        try:
            l3 = self.l3_facade.run_all(ts, portfolio, market)
        except Exception as exc:
            from ..integrations.layer3_adapter import InsufficientLayer3Data
            if not isinstance(exc, InsufficientLayer3Data) or portfolio.positions:
                raise
            portfolio = copy.deepcopy(portfolio)
            portfolio.timestamp = ts
            portfolio.alerts.append(f"SKIP_NO_L3_SURFACE: {exc}")
            risk_skip = RiskSnapshot(
                timestamp=ts,
                metrics={"skipped": True, "reason": str(exc), "option_count": len(market.options_quotes)},
                breaches=["NO_L3_SURFACE"],
                approval_decision="skip",
            )
            attr = self.attribution.record(ts, portfolio, portfolio, [], ll) if self.config.enable_attribution else None
            day_log_rows = self._day_log_rows(ts, market, portfolio, risk_skip, ll)
            self.state.save_snapshot(portfolio=portfolio, risk=risk_skip, fills=[], attribution=attr, lifecycle_log=ll, day_log_rows=day_log_rows)
            logger.info("Skipping tick %s: %s", ts, exc)
            return portfolio
        l4 = self.l4_facade.run_all(ts, market, l3["surface"], l3["greeks"])
        risk_post = self.risk_engine.post_trade_refresh(ts, portfolio, market, l3["greeks"], l3["scenario"])
        ctx = Context(timestamp=ts, market_snapshot=market, option_chain=chain, vol_surface=l3["surface"], greeks_snapshot=l3["greeks"], scenario_cube=l3["scenario"], factor_snapshot=l4["factors"], signal_snapshot=l4["signals"], risk_snapshot=risk_post, portfolio=portfolio, lifecycle_log=ll)
        decision = self.strategy_engine.step(ctx, portfolio)
        proposed_orders = self._orders_from_decision(decision, portfolio, ts, market)
        self.l3_facade.attach_order_greeks(ts, proposed_orders, market, l3["surface"])
        approved, risk_pre = self.risk_engine.pre_trade_check(ts, portfolio, proposed_orders, market, l3["greeks"], l3["scenario"])
        fills, diag = self.execution.execute(approved, market, mode=self.multi_leg_mode)
        pb = copy.deepcopy(portfolio)
        portfolio = self.portfolio_book.apply_fills(portfolio, fills, market)
        portfolio.timestamp = ts
        attr = self.attribution.record(ts, pb, portfolio, fills, ll) if self.config.enable_attribution else None
        day_log_rows = self._day_log_rows(ts, market, portfolio, risk_pre, ll)
        self.state.save_snapshot(portfolio=portfolio, risk=risk_pre, fills=fills, attribution=attr, lifecycle_log=ll, day_log_rows=day_log_rows, decision=decision, orders=proposed_orders)
        return portfolio

    @staticmethod
    def _day_log_rows(ts, market, portfolio, risk, lifecycle_log):
        positions = {p.instrument_id: p for p in portfolio.positions}
        lifecycle_by_instrument = {}
        for event in lifecycle_log.events:
            lifecycle_by_instrument.setdefault(event.instrument_id, []).append(event.event_type)
        rows = []
        for bar in market.futures_bars.values():
            pos = positions.get(bar.instrument_id)
            rows.append({
                "datetime": ts,
                "instrument_id": bar.instrument_id,
                "symbol": bar.symbol,
                "asset_type": AssetType.FUTURE.value,
                "underlying_id": bar.instrument_id,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "bid_px": bar.bid_px,
                "ask_px": bar.ask_px,
                "mid_px": bar.mid_px,
                "last_trade_price": bar.last_trade_price,
                "volume": bar.volume,
                "multiplier": PortfolioBook._mult(bar.instrument_id, market),
                "pos": pos.quantity if pos else 0,
                "position_qty": pos.quantity if pos else 0,
                "position_avg_price": pos.avg_price if pos else 0.0,
                "market_value": BacktestEngine._position_market_value(pos, market) if pos else 0.0,
                "cash": portfolio.cash,
                "total_equity": portfolio.total_equity,
                "realized_pnl": portfolio.realized_pnl,
                "unrealized_pnl": portfolio.unrealized_pnl,
                "event_type": "|".join(lifecycle_by_instrument.get(bar.instrument_id, [])),
                "lifecycle_flag": bool(lifecycle_by_instrument.get(bar.instrument_id)),
                "risk_decision": risk.approval_decision,
            })
        for quote in market.options_quotes.values():
            pos = positions.get(quote.instrument_id)
            rows.append({
                "datetime": ts,
                "instrument_id": quote.instrument_id,
                "symbol": quote.symbol,
                "asset_type": AssetType.CALL_OPTION.value if quote.option_type.lower().startswith("c") else AssetType.PUT_OPTION.value,
                "underlying_id": quote.underlying_id,
                "open": None,
                "high": None,
                "low": None,
                "close": None,
                "bid_px": quote.bid_px,
                "ask_px": quote.ask_px,
                "mid_px": quote.mid_px,
                "last_trade_price": quote.last_trade_price,
                "volume": quote.volume,
                "multiplier": quote.multiplier,
                "pos": pos.quantity if pos else 0,
                "position_qty": pos.quantity if pos else 0,
                "position_avg_price": pos.avg_price if pos else 0.0,
                "market_value": BacktestEngine._position_market_value(pos, market) if pos else 0.0,
                "cash": portfolio.cash,
                "total_equity": portfolio.total_equity,
                "realized_pnl": portfolio.realized_pnl,
                "unrealized_pnl": portfolio.unrealized_pnl,
                "event_type": "|".join(lifecycle_by_instrument.get(quote.instrument_id, [])),
                "lifecycle_flag": bool(lifecycle_by_instrument.get(quote.instrument_id)),
                "risk_decision": risk.approval_decision,
            })
        return rows

    @staticmethod
    def _position_market_value(pos, market):
        if pos is None:
            return 0.0
        quote = market.options_quotes.get(pos.instrument_id)
        bar = market.futures_bars.get(pos.instrument_id)
        price = None
        if quote is not None:
            price = quote.mid_px or ((quote.bid_px + quote.ask_px) / 2 if quote.bid_px and quote.ask_px else quote.last_trade_price)
        elif bar is not None:
            price = bar.mid_px or bar.close or bar.last_trade_price or ((bar.bid_px + bar.ask_px) / 2 if bar.bid_px and bar.ask_px else None)
        return (price or 0.0) * pos.multiplier * pos.quantity

    @staticmethod
    def _orders_from_decision(decision, portfolio, ts, market):
        orders = list(decision.order_proposals)
        positions_by_id = {p.position_id: p for p in portfolio.positions}
        positions_by_instrument = {p.instrument_id: p for p in portfolio.positions}
        for action in decision.exit_actions:
            pos = positions_by_id.get(action.position_id) or positions_by_instrument.get(action.instrument_id)
            if pos is None:
                continue
            side = OrderSide.SELL.value if pos.quantity > 0 else OrderSide.BUY.value
            orders.append(Order(strategy_id=pos.strategy_id, instrument_id=action.instrument_id, side=side, quantity=action.close_quantity, order_type=OrderType.MARKET.value, created_timestamp=ts, reason=action.reason, extra={"source": "exit_action", "position_id": pos.position_id}))
        for action in decision.hedge_actions:
            orders.append(Order(strategy_id="hedge", instrument_id=action.instrument_id, side=action.side, quantity=action.quantity, order_type=OrderType.MARKET.value, created_timestamp=ts, reason=action.reason, extra={"source": "hedge_action", "hedge_type": action.hedge_type}))
        return orders
