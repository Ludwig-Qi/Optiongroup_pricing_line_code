from __future__ import annotations

import sys
import contextlib
import io
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..domain.models import MarketSnapshot, OptionQuote, Order, PortfolioState


class Layer3AdapterError(RuntimeError):
    """Raised when the Layer3 integration cannot produce real outputs."""


class InsufficientLayer3Data(Layer3AdapterError):
    """Raised when real market data cannot support an SVI fit for this tick."""


class SingleExpirySVISurface:
    """Layer5-owned wrapper for one fitted SVI slice.

    It intentionally rejects requests for any other expiry. A single SVI slice
    is a smile/curve, not a full expiry-interpolated surface.
    """

    health_flag = "SVI_SINGLE_EXPIRY"

    def __init__(self, underlying: str, as_of: datetime, expiry: datetime, slice_svi):
        self.underlying = underlying
        self.as_of = as_of
        self.expiry = expiry
        self.slice_svi = slice_svi

    def vol(self, strike: float, expiry: datetime) -> float:
        self._assert_same_expiry(expiry)
        k = np.log(float(strike) / float(self.slice_svi.forward))
        return self.slice_svi.vol(k)

    def atm_vol(self, forward: float, expiry: datetime) -> float:
        self._assert_same_expiry(expiry)
        return self.slice_svi.atm_vol()

    @property
    def expiry_list(self) -> List[datetime]:
        return [self.expiry]

    def _assert_same_expiry(self, expiry: datetime) -> None:
        if abs((expiry - self.expiry).days) >= 1:
            raise Layer3AdapterError(
                "Single-expiry SVI can only price/query the fitted expiry "
                f"{self.expiry.date()}, got {expiry.date()}"
            )


class Layer3Adapter:
    def __init__(self, risk_free_rate=0.03, market_timezone="America/Chicago"):
        self.risk_free_rate = risk_free_rate
        self.market_timezone = ZoneInfo(market_timezone)
        self._loaded = False

    def _load(self):
        if self._loaded:
            return
        layer3_src = Path(__file__).resolve().parents[4] / "layer3" / "pricing-engine-l3-1.2"
        if not layer3_src.exists():
            raise Layer3AdapterError(f"Layer3 source path not found: {layer3_src}")
        if str(layer3_src) not in sys.path:
            sys.path.insert(0, str(layer3_src))
        try:
            from src.fitting.fitting_pipeline import CalibrationPipeline
            from src.fitting.svi_fitting import SVICalibrator
            from src.models.svi import SVIVolSurface
            from src.models.black76 import Black76AnalyticEngine
            from src.core.instrument import VanillaOption, OptionType
            from lets_be_rational import implied_volatility_from_a_transformed_rational_guess
        except Exception as exc:
            raise Layer3AdapterError(f"Failed to import Layer3 dependencies: {exc}") from exc
        self.CalibrationPipeline = CalibrationPipeline
        self.SVICalibrator = SVICalibrator
        self.SVIVolSurface = SVIVolSurface
        self.Black76AnalyticEngine = Black76AnalyticEngine
        self.VanillaOption = VanillaOption
        self.OptionType = OptionType
        self.implied_volatility_from_a_transformed_rational_guess = implied_volatility_from_a_transformed_rational_guess
        self._loaded = True

    def fit_surface(self, timestamp, market: MarketSnapshot):
        self._load()
        as_of = self._to_market_datetime(timestamp)
        quotes, forwards = self._calibration_inputs(market)
        if not quotes:
            raise InsufficientLayer3Data(f"No valid option quotes for Layer3 calibration at {timestamp}")
        market_ivs_by_expiry = self._compute_market_ivs(as_of, quotes, forwards)
        filtered = {expiry: ivs for expiry, ivs in market_ivs_by_expiry.items() if len(ivs) >= 5}
        if len(filtered) < 1:
            raise InsufficientLayer3Data(f"No expiry has at least 5 valid IV points for Layer3 calibration at {timestamp}")
        if len(filtered) == 1:
            expiry, iv_points = next(iter(filtered.items()))
            return self._fit_single_expiry_surface(as_of, quotes, forwards, expiry, iv_points, timestamp)
        try:
            surface = self._fit_multi_expiry_surface(as_of, quotes, forwards, filtered, timestamp)
            surface.health_flag = "SVI_SURFACE"
            return surface
        except Exception as exc:
            raise Layer3AdapterError(f"Layer3 surface calibration failed at {timestamp}: {exc}") from exc

    def _fit_multi_expiry_surface(
        self,
        as_of: datetime,
        quotes: List[Dict],
        forwards: Dict[datetime, float],
        market_ivs_by_expiry: Dict[datetime, List[Tuple[float, float]]],
        timestamp,
    ):
        calibrator = self.SVICalibrator(verbose=False, use_global_opt=False)
        slices = {}
        for expiry, iv_points in market_ivs_by_expiry.items():
            tau = self._year_fraction(as_of, expiry)
            if tau <= 0:
                continue
            slices[expiry] = calibrator.calibrate_slice(iv_points, tau=tau, forward=forwards[expiry])
        if len(slices) < 2:
            raise InsufficientLayer3Data(f"Layer3 surface needs at least 2 calibrated expiries at {timestamp}, got {len(slices)}")
        return self.SVIVolSurface(
            underlying=quotes[0].get("underlying", "UNKNOWN"),
            as_of=as_of,
            slices=slices,
            extrapolate="flat",
        )

    def _fit_single_expiry_surface(
        self,
        as_of: datetime,
        quotes: List[Dict],
        forwards: Dict[datetime, float],
        expiry: datetime,
        iv_points: List[Tuple[float, float]],
        timestamp,
    ):
        forward = forwards[expiry]
        tau = (expiry - as_of).days / 365.25
        tau = self._year_fraction(as_of, expiry)
        if tau <= 0:
            raise Layer3AdapterError(f"Single-expiry SVI expiry is not after as_of at {timestamp}: {expiry}")
        calibrator = self.SVICalibrator(verbose=False, use_global_opt=False)
        try:
            slice_svi = calibrator.calibrate_slice(iv_points, tau=tau, forward=forward)
        except Exception as exc:
            raise Layer3AdapterError(f"Single-expiry SVI calibration failed for {expiry.date()} at {timestamp}: {exc}") from exc
        underlying = quotes[0].get("underlying", "UNKNOWN")
        return SingleExpirySVISurface(underlying=underlying, as_of=as_of, expiry=expiry, slice_svi=slice_svi)

    def _compute_market_ivs(
        self,
        as_of: datetime,
        quotes: List[Dict],
        forwards: Dict[datetime, float],
    ) -> Dict[datetime, List[Tuple[float, float]]]:
        market_ivs_by_expiry = {}
        for quote in quotes:
            expiry = quote["expiry"]
            forward = forwards.get(expiry)
            tau = self._year_fraction(as_of, expiry)
            if forward is None or forward <= 0 or tau <= 0:
                continue
            try:
                iv = self.implied_volatility_from_a_transformed_rational_guess(
                    price=quote["price"],
                    F=forward,
                    K=quote["strike"],
                    T=tau,
                    q=1.0 if quote["is_call"] else -1.0,
                )
            except Exception:
                continue
            if 0 < iv < 2.0:
                market_ivs_by_expiry.setdefault(expiry, []).append((np.log(quote["strike"] / forward), iv))
        return market_ivs_by_expiry

    def portfolio_greeks(self, timestamp, portfolio: PortfolioState, market: MarketSnapshot, surface):
        return self.instrument_greeks(timestamp, portfolio.positions, market, surface)

    def order_greeks(self, timestamp, orders: Iterable[Order], market: MarketSnapshot, surface):
        pseudo_positions = []
        for order in orders:
            q = market.options_quotes.get(order.instrument_id)
            if q is None:
                continue
            signed_qty = order.quantity if order.side == "BUY" else -order.quantity
            pseudo_positions.append(type("_OrderPosition", (), {
                "instrument_id": order.instrument_id,
                "quantity": signed_qty,
            })())
        return self.instrument_greeks(timestamp, pseudo_positions, market, surface)

    def instrument_greeks(self, timestamp, positions, market: MarketSnapshot, surface):
        self._load()
        engine = self.Black76AnalyticEngine(rate=self.risk_free_rate)
        by_instrument = {}
        by_underlier = {}
        for pos in positions:
            q = market.options_quotes.get(pos.instrument_id)
            if q is None or not q.strike or not q.expiration:
                continue
            forward = self._forward(q.underlying_id or 0, market)
            if forward <= 0:
                continue
            expiry = self._to_market_datetime(q.expiration)
            opt_type = self.OptionType.CALL if q.option_type.lower().startswith("c") else self.OptionType.PUT
            instrument = self.VanillaOption(strike=q.strike, expiry=expiry, option_type=opt_type, underlying=str(q.underlying_id or ""))
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    gs = engine.calculate(instrument, {"forward": forward, "vol_surface": surface, "rate": self.risk_free_rate})
            except Exception as exc:
                raise Layer3AdapterError(f"Layer3 Greek calculation failed for {q.instrument_id} at {timestamp}: {exc}") from exc
            qty = getattr(pos, "quantity", 0)
            vals = {
                "delta": gs.delta * qty,
                "gamma": gs.gamma * qty,
                "vega": gs.vega * qty,
                "theta": gs.theta * qty,
                "rho": gs.rho * qty,
            }
            by_instrument[q.instrument_id] = vals
            uid = q.underlying_id or 0
            by_underlier.setdefault(uid, {"delta": 0.0, "gamma": 0.0, "vega": 0.0, "theta": 0.0, "rho": 0.0})
            for key, value in vals.items():
                by_underlier[uid][key] += value
        return by_instrument, by_underlier

    def _calibration_inputs(self, market: MarketSnapshot) -> Tuple[List[Dict], Dict[datetime, float]]:
        quotes = []
        forwards = {}
        for q in market.options_quotes.values():
            if not q.strike or not q.expiration:
                continue
            price = self._valid_price(q)
            if price is None:
                continue
            expiry = self._to_market_datetime(q.expiration)
            forward = self._forward(q.underlying_id or 0, market)
            if forward <= 0:
                continue
            quotes.append({
                "strike": q.strike,
                "price": price,
                "expiry": expiry,
                "is_call": q.option_type.lower().startswith("c"),
                "underlying": str(q.underlying_id or ""),
            })
            forwards.setdefault(expiry, forward)
        return quotes, forwards

    @staticmethod
    def _valid_price(q: OptionQuote):
        for value in (q.mid_px, q.last_trade_price):
            if value is not None and pd.notna(value) and value > 0:
                return float(value)
        if (
            q.bid_px is not None and q.ask_px is not None
            and pd.notna(q.bid_px) and pd.notna(q.ask_px)
            and q.bid_px > 0 and q.ask_px > 0
        ):
            return float((q.bid_px + q.ask_px) / 2)
        return None

    def _to_market_datetime(self, value):
        ts = pd.Timestamp(value)
        if ts.tzinfo is None:
            ts = ts.tz_localize(self.market_timezone)
        else:
            ts = ts.tz_convert(self.market_timezone)
        return ts.to_pydatetime()

    @staticmethod
    def _forward(uid, market: MarketSnapshot):
        b = market.futures_bars.get(uid)
        if b is None:
            return 0.0
        for attr in ("mid_px", "close", "last_trade_price"):
            value = getattr(b, attr, None)
            if value is not None and pd.notna(value) and value > 0:
                return float(value)
        if b.bid_px is not None and b.ask_px is not None and pd.notna(b.bid_px) and pd.notna(b.ask_px):
            return float((b.bid_px + b.ask_px) / 2)
        return 0.0

    @staticmethod
    def _year_fraction(start: datetime, end: datetime) -> float:
        return max((end - start).total_seconds() / (365.25 * 24 * 60 * 60), 0.0)
