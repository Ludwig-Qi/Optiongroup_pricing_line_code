"""事件驱动的期权策略回测引擎。

核心模块:
- domain: 全局数据契约 (dataclass)
- data: 市场数据读取与快照
- pricing: 定价引擎 (L3 Black-76 + L4 因子信号)
- backtest: 时钟、生命周期、总调度、状态管理
- strategy: 策略引擎与 7 个策略原语
- execution: 订单执行、成交模拟、成本模型
- risk: 风控引擎
- attribution: 收益归因
- reports: 指标计算与导出
"""
__version__ = "0.1.0"
