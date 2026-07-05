from abc import ABC, abstractmethod

class StochasticProcess(ABC):
    """底层资产动态过程基类。"""
    
    @abstractmethod
    def drift(self, spot: float, time: float) -> float:
        ...
    
    @abstractmethod
    def diffusion(self, spot: float, time: float) -> float:
        ...
