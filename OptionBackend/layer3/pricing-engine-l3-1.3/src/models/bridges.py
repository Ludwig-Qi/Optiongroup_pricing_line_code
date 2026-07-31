import QuantLib as ql
from datetime import datetime
from typing import Optional, Dict, Union
from src.core.greeks_snapshot import GreeksSnapshot
from src.core.instrument import OptionType


def _to_ql_date(dt: Union[datetime, ql.Date]) -> ql.Date:
    """统一日期转换"""
    if isinstance(dt, ql.Date):
        return dt
    return ql.Date(dt.day, dt.month, dt.year)

def black76_analytic_price(
    spot: float, 
    strike: float, 
    expiry: datetime,
    rate: float, 
    dividend: float, 
    sigma: float,
    is_call: OptionType,
    evaluation_date: Optional[datetime] = None
) -> GreeksSnapshot:
    """
    Black-76 解析定价
    Args:
        spot: 标的资产价格（现货或期货）
        strike: 行权价
        expiry: 到期日
        rate: 无风险利率
        dividend: 股息率/便利收益率
        sigma: 波动率
        is_call: True=看涨, False=看跌
        evaluation_date: 评估日期（默认今天）
    
    Returns:
        价格和 Greeks 字典
    """
    #print("=== DEBUG: black76_analytic_price 被调用 ===")
    #print(f"spot: {spot}")
    #print(f"strike: {strike}")
    #print(f"expiry: {expiry}")
    #print(f"rate: {rate}")
    #print(f"dividend: {dividend}")
    #print(f"sigma: {sigma}")
    #print(f"is_call (OptionType): {is_call}")
    #print(f"is_call == OptionType.CALL: {is_call == OptionType.CALL}")
    # 设置评估日期
    if evaluation_date is None:
        eval_date = ql.Date().todaysDate()
    else:
        eval_date = _to_ql_date(evaluation_date)
    
    ql.Settings.instance().evaluationDate = eval_date
    
    # 创建收益和行权结构
    payoff = ql.PlainVanillaPayoff(
        ql.Option.Call if is_call == OptionType.CALL else ql.Option.Put, strike
    )
    exercise = ql.EuropeanExercise(_to_ql_date(expiry))
    option = ql.EuropeanOption(payoff, exercise)
    
    # 市场数据
    day_counter = ql.Actual365Fixed()
    spot_handle = ql.QuoteHandle(ql.SimpleQuote(spot))
    
    # 利率曲线
    risk_free_ts = ql.YieldTermStructureHandle(
        ql.FlatForward(eval_date, rate, day_counter)
    )
    
    # 股息/便利收益率曲线
    dividend_ts = ql.YieldTermStructureHandle(
        ql.FlatForward(eval_date, dividend, day_counter)
    )
    
    # 波动率曲线
    vol_ts = ql.BlackVolTermStructureHandle(
        ql.BlackConstantVol(eval_date, ql.TARGET(), sigma, day_counter)
    )
    
    
    # 期货期权使用 Black-76 模型
    process = ql.BlackProcess(spot_handle, risk_free_ts, vol_ts)
    
    
    # 设置定价引擎
    option.setPricingEngine(ql.AnalyticEuropeanEngine(process))
    
    # 计算 Greeks
    # 注意：theta 需要根据实际天数进行调整
    """
    #保留用原始输出,已改为下方的GreekSnapshot 输出
    return {
        "price": option.NPV(),
        "delta": option.delta(),
        "gamma": option.gamma(),
        "theta": option.thetaPerDay(),  # 每天的 theta
        "theta_per_year": option.theta(),  # 每年的 theta
        "vega": option.vega(),
        "rho": option.rho(),
        "strike_sensitivity": option.strikeSensitivity() if hasattr(option, 'strikeSensitivity') else None,
    }
    
    """
    
    return {
        "price": option.NPV(),
        "delta": option.delta(),
        "gamma": option.gamma(),
        "theta": option.thetaPerDay(),
        "vega": option.vega(),
        "rho": option.rho(),
    }


"""
总结：
1, Date Object 在ql 内部标定时间
2, ql.Settings.instance().evaluationDate = eval_date Settings环境提供设置evaluation date
3, PlainVanilla payoff 提供一般期权的payoff 行权结构 (Put/Call, Strike Price)
4, Exerceise 提供行权的方式(欧式/美式/百慕大)
5, Option object 根据3/4信息创建, 提供计算价格的方式
6, 






"""