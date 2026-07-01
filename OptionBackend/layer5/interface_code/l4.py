from __future__ import annotations

from typing import Any, Dict, Mapping

from .contracts import (
    FactorSnapshot,
    GreeksSnapshot,
    MarketSnapshot,
    SignalSnapshot,
    VolSurfaceSnapshot,
)


class FactorEngine:
    def __init__(self, config: Dict[str, Any] | None = None):
        self.config = config or {}

    def run(
        self,
        timestamp: str,
        market: MarketSnapshot,
        surface: VolSurfaceSnapshot,
        greeks: GreeksSnapshot,
    ) -> FactorSnapshot:
        return FactorSnapshot(
            timestamp=timestamp,
            factors={
                "underlier_level": {},
                "option_level": {},
            },
            health_flag="EMPTY",
        )


class SignalEngine:
    def __init__(
        self,
        signal_source: Mapping[str, Dict[str, Any]] | None = None,
        config: Dict[str, Any] | None = None,
    ):
        self.signal_source = signal_source
        self.config = config or {}

    def run(
        self,
        timestamp: str,
        factors: FactorSnapshot,
        market: MarketSnapshot,
    ) -> SignalSnapshot:
        if self.signal_source is None:
            return SignalSnapshot(
                timestamp=timestamp,
                signals={},
                health_flag="EMPTY",
            )

        payload = dict(self.signal_source.get(timestamp, {}))
        return SignalSnapshot(
            timestamp=timestamp,
            signals=payload,
            health_flag="OK",
        )


class L4EngineFacade:
    def __init__(self, factor_engine: FactorEngine, signal_engine: SignalEngine):
        self.factor_engine = factor_engine
        self.signal_engine = signal_engine

    def run_all(
        self,
        timestamp: str,
        market: MarketSnapshot,
        surface: VolSurfaceSnapshot,
        greeks: GreeksSnapshot,
    ) -> Dict[str, Any]:
        factors = self.factor_engine.run(
            timestamp=timestamp,
            market=market,
            surface=surface,
            greeks=greeks,
        )
        signals = self.signal_engine.run(
            timestamp=timestamp,
            factors=factors,
            market=market,
        )
        return {
            "factors": factors,
            "signals": signals,
        }
