from src.core.pricing_engine import PricingEngine
from src.core.instrument import  VanillaOption
from src.core.greeks_snapshot import GreeksSnapshot
from src.core.surface import VolSurface
from .bridges import black76_analytic_price
from datetime import datetime
from typing import Optional, Dict, Union
class Black76AnalyticEngine(PricingEngine):
    """基于 QuantLib-Py 的 BS 解析引擎。"""
    
    def __init__(self, rate: float = 0.03, dividend: float = 0.0):
        self.rate = rate
        self.dividend = dividend

    
    def calculate(self, instrument: VanillaOption, market_data: dict, surface: VolSurface = None, time: Optional[datetime] = None) -> GreeksSnapshot:
        if surface is not None:
            sigma = surface.vol(instrument.strike, instrument.expiry)
        elif "volatility" in market_data and market_data["volatility"] is not None:
            sigma = market_data["volatility"]
        else:
            vol_surface = market_data.get("vol_surface")
            if vol_surface is None:
                raise ValueError("market_data must contain either 'volatility' or 'vol_surface'")
            sigma = vol_surface.vol(instrument.strike, instrument.expiry)
        rate_1 = market_data.get("rate", self.rate)
        
        result = black76_analytic_price(
            spot=market_data["forward"],
            strike=instrument.strike,
            expiry=instrument.expiry,
            rate=rate_1,
            dividend=self.dividend,
            sigma=sigma,
            is_call=instrument.option_type,
            evaluation_date=time
        )
        
        
        return GreeksSnapshot(
            price=result["price"],
            delta=result["delta"],
            gamma=result["gamma"],
            theta=result["theta"],
            vega=result["vega"],
            rho=result["rho"],
        )
