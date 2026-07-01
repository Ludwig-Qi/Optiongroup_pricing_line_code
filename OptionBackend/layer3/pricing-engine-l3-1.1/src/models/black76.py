from src.core.pricing_engine import PricingEngine
from src.core.instrument import  VanillaOption
from src.core.greeks_snapshot import GreeksSnapshot
from .bridges import black76_analytic_price

class Black76AnalyticEngine(PricingEngine):
    """基于 QuantLib-Py 的 BS 解析引擎。"""
    
    def __init__(self, rate: float = 0.03, dividend: float = 0.0):
        self.rate = rate
        self.dividend = dividend
    
    def calculate(self, instrument: VanillaOption, market_data: dict) -> GreeksSnapshot:
        
        sigma = market_data.get("volatility", 0.20)  # 阶段 2 先硬取，后续接曲面
        
        result = black76_analytic_price(
            spot=market_data["forward"],
            strike=instrument.strike,
            expiry=instrument.expiry,
            rate=self.rate,
            dividend=self.dividend,
            sigma=sigma,
            is_call=instrument.option_type,
        )
        
        
        return GreeksSnapshot(
            price=result["price"],
            delta=result["delta"],
            gamma=result["gamma"],
            theta=result["theta"],
            vega=result["vega"],
            rho=result["rho"],
        )
