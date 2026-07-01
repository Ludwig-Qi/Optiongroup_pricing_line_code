from abc import ABC, abstractmethod
from datetime import datetime
from enum import Enum

class OptionType(Enum):
    CALL = 1
    PUT = -1

class Instrument(ABC):
    """资产基类。期权的具体化见子类。"""
    pass

class VanillaOption(Instrument):
    """普通香草期权。一个 Instrument 只知道自己是什么，不知道谁来定价。"""
    def __init__(self, strike: float, expiry: datetime, 
                 option_type: OptionType, underlying: str):
        self.strike = strike
        self.expiry = expiry
        self.option_type = option_type
        self.underlying = underlying