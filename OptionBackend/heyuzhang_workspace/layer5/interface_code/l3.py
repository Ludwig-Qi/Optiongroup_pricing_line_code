from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any, Dict

_ROOT = Path(__file__).resolve().parents[2]
_QYB_BACKEND = _ROOT / "results/private/qyb_workspace/yibin-optionbackend"
for _path in (_QYB_BACKEND, _ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import numpy as np

from OptionBackend.layer2.engines.calibration.svi_calibration import calibrate_svi_smile
from OptionBackend.layer2.engines.greeks.engine import GreeksEngineCore, ScenarioEngineCore
from OptionBackend.layer2.engines.pricing.black_formula import implied_vol_from_price
from OptionBackend.layer2.engines.pricing.types import OptionType
from OptionBackend.layer2.engines.vol_surface.black_variance_surface import BlackVarianceSurface
from OptionBackend.layer2.engines.vol_surface.delta_adapter import DeltaVolSurfaceAdapter

from .contracts import (
    GreeksSnapshot,
    MarketSnapshot,
    OptionChainSnapshot,
    PortfolioState,
    ScenarioCube,
    VolSurfaceSnapshot,
)
from .datastore import OptionChainBuilder


class VolSurfaceEngine:
    def __init__(self, config: Dict[str, Any] | None = None):
        self.config = config or {}
        self.risk_free_rate = float(self.config.get("risk_free_rate", 0.03))
        self.target_deltas = list(self.config.get("target_deltas", [0.25, 0.50, 0.75]))
        self.use_svi_calibration = bool(self.config.get("use_svi_calibration", True))

    def _forward_for_chain(self, underlier_id: int, market: MarketSnapshot) -> float:
        bar = market.futures_bars.get(underlier_id)
        if bar is None:
            return 0.0
        for attr in ("mid_px", "close", "last_trade_price"):
            val = getattr(bar, attr, None)
            if val is not None and val > 0:
                return float(val)
        if bar.bid_px is not None and bar.ask_px is not None:
            return float((bar.bid_px + bar.ask_px) / 2.0)
        return 0.0

    def _build_surface_for_chain(
        self,
        chain,
        forward: float,
        timestamp: str,
    ) -> Dict[str, Any]:
        if forward <= 0.0 or not chain:
            return {"type": "empty_surface", "health": "EMPTY"}

        expiry_buckets: Dict[str, list] = {}
        for quote in chain:
            if quote.strike is None or quote.expiration is None:
                continue
            expiry_buckets.setdefault(quote.expiration, []).append(quote)

        expiries = []
        vol_slices = []
        svi_params = {}

        for expiration, quotes in sorted(expiry_buckets.items()):
            strikes = []
            vols = []
            expiry_years = 0.0
            for q in quotes:
                mid = q.mid_px
                if mid is None and q.bid_px is not None and q.ask_px is not None:
                    mid = (q.bid_px + q.ask_px) / 2.0
                if mid is None or mid <= 0 or q.strike is None or q.strike <= 0:
                    continue

                t_years = self._year_fraction(timestamp, expiration)
                if t_years <= 0:
                    continue
                expiry_years = t_years
                opt = OptionType.Call if str(q.option_type).upper().startswith("C") else OptionType.Put
                try:
                    iv = implied_vol_from_price(
                        opt,
                        float(q.strike),
                        forward,
                        float(mid),
                        t_years,
                        discount=math.exp(-self.risk_free_rate * t_years),
                    )
                except (ValueError, RuntimeError):
                    continue
                if not math.isfinite(iv) or iv <= 0:
                    continue
                strikes.append(float(q.strike))
                vols.append(float(iv))

            if len(strikes) < 3:
                continue

            order = np.argsort(strikes)
            strikes_arr = np.asarray(strikes, dtype=float)[order]
            vols_arr = np.asarray(vols, dtype=float)[order]
            expiries.append(expiry_years)
            vol_slices.append((strikes_arr, vols_arr))

            if self.use_svi_calibration:
                model = calibrate_svi_smile(forward, expiry_years, strikes_arr, vols_arr)
                svi_params[expiration] = {
                    "a": model.a,
                    "b": model.b,
                    "sigma": model.sigma,
                    "rho": model.rho,
                    "m": model.m,
                }
                vols_arr = np.array([model.model_vol(k) for k in strikes_arr])

            vol_slices[-1] = (strikes_arr, vols_arr)

        if not expiries:
            return {"type": "empty_surface", "health": "EMPTY"}

        strikes_union = sorted({k for s, _ in vol_slices for k in s.tolist()})
        vol_matrix = np.zeros((len(strikes_union), len(expiries)))
        for j, (strikes_arr, vols_arr) in enumerate(vol_slices):
            for i, strike in enumerate(strikes_union):
                vol_matrix[i, j] = float(np.interp(strike, strikes_arr, vols_arr))

        surface = BlackVarianceSurface(
            expiries=np.asarray(expiries),
            strikes=np.asarray(strikes_union, dtype=float),
            vol_matrix=vol_matrix,
        )
        adapter = DeltaVolSurfaceAdapter(target_deltas=self.target_deltas)
        delta_grid = adapter.build_delta_grid(surface, forward, expiries)

        return {
            "type": "black_variance_surface",
            "forward": forward,
            "surface": surface,
            "delta_grid": delta_grid.to_dict(orient="records"),
            "svi_params": svi_params,
            "health": "OK",
        }

    @staticmethod
    def _year_fraction(start_ts: str, expiration: str) -> float:
        import pandas as pd

        start = pd.Timestamp(start_ts)
        end = pd.Timestamp(expiration)
        return max((end - start).total_seconds() / (365.0 * 24.0 * 3600.0), 0.0)

    def run(
        self,
        timestamp: str,
        option_chain: OptionChainSnapshot,
        market: MarketSnapshot,
    ) -> VolSurfaceSnapshot:
        surfaces = {}
        for underlier_id, chain in option_chain.by_underlier.items():
            forward = self._forward_for_chain(underlier_id, market)
            surfaces[underlier_id] = self._build_surface_for_chain(chain, forward, timestamp)

        health = "OK" if surfaces else "EMPTY"
        return VolSurfaceSnapshot(
            timestamp=timestamp,
            surface_id=f"surface-{timestamp}",
            surfaces=surfaces,
            health_flag=health,
        )


class GreeksEngine:
    def __init__(self, config: Dict[str, Any] | None = None):
        self.config = config or {}
        self._core = GreeksEngineCore(risk_free_rate=float(self.config.get("risk_free_rate", 0.03)))

    def _quotes_from_market(self, market: MarketSnapshot, timestamp: str) -> Dict[int, Dict[str, Any]]:
        quotes: Dict[int, Dict[str, Any]] = {}
        for instrument_id, quote in market.options_quotes.items():
            forward = 0.0
            if quote.underlying_id is not None:
                bar = market.futures_bars.get(quote.underlying_id)
                if bar is not None:
                    forward = float(bar.mid_px or bar.close or 0.0)
            expiry_years = VolSurfaceEngine._year_fraction(timestamp, quote.expiration or timestamp)
            quotes[instrument_id] = {
                "option_type": quote.option_type,
                "strike": quote.strike,
                "forward": forward,
                "expiry_years": expiry_years,
                "iv_black76": quote.extra.get("iv_black76"),
            }
        return quotes

    def run(
        self,
        timestamp: str,
        portfolio: PortfolioState,
        market: MarketSnapshot,
        surface: VolSurfaceSnapshot,
    ) -> GreeksSnapshot:
        positions = {p.instrument_id: p.quantity for p in portfolio.positions}
        quotes = self._quotes_from_market(market, timestamp)

        # attach surface vol if available
        for underlier_id, surf in surface.surfaces.items():
            bvs = surf.get("surface") if isinstance(surf, dict) else None
            if bvs is None:
                continue
            for instrument_id, q in quotes.items():
                quote = market.options_quotes.get(instrument_id)
                if quote is None or quote.underlying_id != underlier_id:
                    continue
                if q.get("strike") and q.get("expiry_years"):
                    q["iv_black76"] = bvs.black_vol(q["expiry_years"], q["strike"])

        by_instrument, by_underlier = self._core.run_portfolio(positions, quotes)
        return GreeksSnapshot(
            timestamp=timestamp,
            by_instrument=by_instrument,
            by_underlier=by_underlier,
            health_flag="OK" if by_instrument else "EMPTY",
        )


class ScenarioEngine:
    def __init__(self, config: Dict[str, Any] | None = None):
        self.config = config or {}
        self._core = ScenarioEngineCore(
            risk_free_rate=float(self.config.get("risk_free_rate", 0.03)),
            spot_bump=float(self.config.get("spot_bump", 0.01)),
            vol_bump=float(self.config.get("vol_bump", 0.01)),
        )

    def run(
        self,
        timestamp: str,
        portfolio: PortfolioState,
        market: MarketSnapshot,
        surface: VolSurfaceSnapshot,
    ) -> ScenarioCube:
        positions = {p.instrument_id: p.quantity for p in portfolio.positions}
        quotes: Dict[int, Dict[str, Any]] = {}
        for instrument_id, quote in market.options_quotes.items():
            forward = 0.0
            if quote.underlying_id is not None:
                bar = market.futures_bars.get(quote.underlying_id)
                if bar is not None:
                    forward = float(bar.mid_px or bar.close or 0.0)
            quotes[instrument_id] = {
                "option_type": quote.option_type,
                "strike": quote.strike,
                "forward": forward,
                "expiry_years": VolSurfaceEngine._year_fraction(timestamp, quote.expiration or timestamp),
                "iv_black76": quote.extra.get("iv_black76"),
            }

        base_surface = None
        for surf in surface.surfaces.values():
            if isinstance(surf, dict) and surf.get("surface") is not None:
                base_surface = surf["surface"]
                break

        scenarios = self._core.run_scenarios(positions, quotes, base_surface)
        by_scenario = {k: {"portfolio_pnl": v} for k, v in scenarios.items()}
        return ScenarioCube(
            timestamp=timestamp,
            by_scenario=by_scenario,
            health_flag="OK",
        )


class L3EngineFacade:
    def __init__(
        self,
        vol_surface_engine: VolSurfaceEngine,
        greeks_engine: GreeksEngine,
        scenario_engine: ScenarioEngine,
        chain_builder: OptionChainBuilder,
    ):
        self.vol_surface_engine = vol_surface_engine
        self.greeks_engine = greeks_engine
        self.scenario_engine = scenario_engine
        self.chain_builder = chain_builder

    def run_all(
        self,
        timestamp: str,
        portfolio: PortfolioState,
        market: MarketSnapshot,
    ) -> Dict[str, Any]:
        option_chain = self.chain_builder.build(market)
        surface = self.vol_surface_engine.run(
            timestamp=timestamp,
            option_chain=option_chain,
            market=market,
        )
        greeks = self.greeks_engine.run(
            timestamp=timestamp,
            portfolio=portfolio,
            market=market,
            surface=surface,
        )
        scenario = self.scenario_engine.run(
            timestamp=timestamp,
            portfolio=portfolio,
            market=market,
            surface=surface,
        )

        return {
            "option_chain": option_chain,
            "surface": surface,
            "greeks": greeks,
            "scenario": scenario,
        }
