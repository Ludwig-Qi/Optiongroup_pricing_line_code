from abc import ABC, abstractmethod
from .instrument import Instrument
from .greeks_snapshot import GreeksSnapshot

class PricingEngine(ABC):
    """定价引擎基类"""
    
    @abstractmethod
    def calculate(self, instrument: Instrument, market_data: dict) -> GreeksSnapshot:
        """给定资产和市场数据，返回统一 Greeks 快照。"""
        ...

class ModelRouter:
    """模型路由器——决定用哪个引擎来定价"""
    
    def __init__(self):
        self._engines: dict[str, PricingEngine] = {}
        self._rules: list = []
    
    def register_engine(self, name: str, engine: PricingEngine):
        self._engines[name] = engine
    
    def route(self, instrument: Instrument, market_data: dict) -> PricingEngine:
        default = list(self._engines.values())[0] if self._engines else None
        if default is None:
            raise RuntimeError("No engine registered")
        return default