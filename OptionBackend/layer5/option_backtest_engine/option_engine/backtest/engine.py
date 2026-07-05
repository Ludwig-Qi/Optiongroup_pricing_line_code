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
        """获取合约乘数。直接使用原始数据值，上游数据修复后即正确。"""
        q = market.options_quotes.get(iid)
        if q and q.multiplier: return q.multiplier
        b = market.futures_bars.get(iid)
        if b: return b.extra.get("contract_multiplier", 1.0)
        return 1.0

class L3Facade:
    """L3 定价门面。
    
    两种模式:
      "minimal": 纯 math 库 Black-76 自算 (零外部依赖)
      "real": 调用同事 CalibrationPipeline (Jackel IV + SVI 拟合) → SVIVolSurface
              曲面同时存入 VolSurfaceSnapshot.surfaces 供 L4 用 .atm_vol() 查询
    """
    
    def __init__(self, risk_free_rate=0.03, impl="real", strike_band=0.05):
        self.chain_builder = OptionChainBuilder(); self.impl = impl; self.r = risk_free_rate; self.strike_band = strike_band
        from ..pricing.l3_minimal import GreeksMinimal, ScenarioMinimal
        self._gr = GreeksMinimal(risk_free_rate=risk_free_rate)  # engine 在 _init_real() 后注入
        self._sc = ScenarioMinimal(risk_free_rate=risk_free_rate)
        self._real_pipeline = None
        self._ql_engine = None; self._ql_VO = None; self._ql_OT = None

    def _init_real(self):
        """延迟导入 CalibrationPipeline。Jackel API 兼容: 新版 uses (price,F,K,T,q) 位置参数。"""
        if self._real_pipeline is not None:
            return
        import sys, pathlib
        _src = pathlib.Path(__file__).resolve().parents[4] / "layer3" / "pricing-engine-l3-1.2"
        if str(_src) not in sys.path:
            sys.path.insert(0, str(_src))
        from src.fitting.fitting_pipeline import CalibrationPipeline
        # Jackel API 修复: 替换 MarketIVProcessor 的 compute_market_ivs 方法
        from src.fitting.market_iv_processor import MarketIVProcessor
        from lets_be_rational import implied_volatility_from_a_transformed_rational_guess as _jackel
        _orig_compute = MarketIVProcessor.compute_market_ivs
        def _patched_compute(self, option_quotes, forwards):
            market_ivs = {}
            for quote in option_quotes:
                expiry = quote['expiry']
                tau = (expiry - self.as_of).days / 365.25
                forward = forwards.get(expiry)
                if forward is None: continue
                try:
                    iv = _jackel(
                        quote['price'], forward, quote['strike'], tau,
                        1.0 if quote['is_call'] else -1.0)
                    if iv > 0 and iv < 2.0:
                        k = __import__('numpy').log(quote['strike'] / forward)
                        market_ivs.setdefault(expiry, []).append((k, iv))
                except: pass
            return market_ivs
        MarketIVProcessor.compute_market_ivs = _patched_compute
        # 3) 静默 bridges.py 调试刷屏
        import builtins as _bi
        _orig_print = _bi.print
        def _quiet(*a, **kw):
            import traceback as _tb
            frames = _tb.extract_stack()
            if len(frames) >= 2 and 'bridges.py' in frames[-2].filename:
                return
            _orig_print(*a, **kw)
        _bi.print = _quiet
        # 4) 创建同于 QuantLib Greeks 引擎
        from src.models.black76 import Black76AnalyticEngine
        from src.core.instrument import VanillaOption as _VO, OptionType as _OT
        self._ql_engine = Black76AnalyticEngine(rate=self.r)
        self._ql_VO = _VO; self._ql_OT = _OT
        self._real_pipeline = CalibrationPipeline

    def _option_quote_to_dict(self, q):
        import pandas as pd
        from datetime import datetime
        mid = q.mid_px or ((q.bid_px + q.ask_px) / 2 if q.bid_px and q.ask_px else 0)
        expiry = pd.Timestamp(q.expiration).to_pydatetime() if q.expiration else datetime.now(datetime.timezone.utc)
        return {"strike": q.strike, "price": mid, "expiry": expiry,
                "is_call": q.option_type.lower().startswith("c"),
                "underlying": str(q.underlying_id or "")}

    def run_all(self, timestamp, portfolio, market):
        chain = self.chain_builder.build(market)
        if self.impl == "real":
            self._init_real()
            # 将 QuantLib 引擎注入 GreeksMinimal
            self._gr._ql = self._ql_engine; self._gr._VO = self._ql_VO; self._gr._OT = self._ql_OT
            import pandas as pd
            from datetime import datetime
            # 兼容 tz-aware / tz-naive 两种时间戳格式
            ts_raw = pd.Timestamp(timestamp)
            ts_dt = ts_raw.to_pydatetime() if ts_raw.tz is not None else ts_raw.tz_localize('UTC').to_pydatetime()
            pipeline = self._real_pipeline(as_of=ts_dt)
            pipeline.calibrator.use_global_opt = False
            option_quotes = []
            forwards = {}
            for uid, quotes in chain.by_underlier.items():
                bar = market.futures_bars.get(uid)
                F = 0.0
                if bar:
                    F = next((float(getattr(bar, a, 0)) for a in ("mid_px","close","last_trade_price")
                              if getattr(bar, a) and getattr(bar, a)>0), 0)
                for q in quotes:
                    d = self._option_quote_to_dict(q)
                    if d["price"] > 0:
                        option_quotes.append(d)
                        if d["expiry"] not in forwards:
                            forwards[d["expiry"]] = F
            try:
                surface_obj = pipeline.calibrate_surface(option_quotes, forwards, spot=0.0)
            except Exception as e:
                logger = logging.getLogger(__name__)
                logger.warning("Real pipeline failed: %s", e)
                surface_obj = None
            if surface_obj is not None:
                sf = VolSurfaceSnapshot(timestamp=timestamp,
                    surface_id=f"svi-{timestamp}", surfaces=surface_obj, health_flag="SVI")
                # Greeks/情景: 直接传 SVIVolSurface, 内部 .vol(K,T) 查询 sigma
                gr = self._gr.run(timestamp, portfolio, market, sf)
                sc = self._sc.run(timestamp, portfolio, market, sf)
            else:
                sf = VolSurfaceSnapshot(timestamp=timestamp, health_flag="PLACEHOLDER")
                gr = PortfolioGreeksSnapshot(timestamp=timestamp, health_flag="PLACEHOLDER")
                sc = ScenarioCube(timestamp=timestamp, health_flag="PLACEHOLDER")
        else:
            sf = VolSurfaceSnapshot(timestamp=timestamp, health_flag="PLACEHOLDER_DEPRECATED")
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
        self.l3_facade = L3Facade(risk_free_rate=config.risk_free_rate, impl=config.l3_impl, strike_band=getattr(config, "l3_strike_band", 0.05))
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
