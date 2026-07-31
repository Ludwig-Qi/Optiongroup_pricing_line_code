from abc import ABC, abstractmethod
from datetime import datetime
from enum import Enum


class OptionType(Enum):
    CALL = 1
    PUT = -1

    @classmethod
    def from_string(cls, s: str) -> "OptionType":
        """从字符串转换为枚举（兼容各种输入格式）"""
        s = s.upper().strip()
        if s in ("CALL", "C", "1"):
            return cls.CALL
        if s in ("PUT", "P", "-1"):
            return cls.PUT
        raise ValueError(f"Unknown option type: {s}")
    
    def to_string(self) -> str:
        """转换为字符串，便于外部交互"""
        return self.name  # "CALL" 或 "PUT"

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

