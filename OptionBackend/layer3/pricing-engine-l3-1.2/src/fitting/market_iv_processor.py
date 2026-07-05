
import numpy as np
from datetime import datetime
from typing import List, Dict, Tuple
from lets_be_rational import implied_volatility_from_a_transformed_rational_guess

class MarketIVProcessor:
    """使用Jackel算法从市场报价提取IV散点"""
    
    def __init__(self, as_of: datetime):
        self.as_of = as_of
    
    def compute_market_ivs(
        self, 
        option_quotes: List[Dict],  # 每个dict: {strike, price, expiry, is_call}
        forwards: Dict[datetime, float]  # 每个到期日的远期价格
    ) -> Dict[datetime, List[Tuple[float, float]]]:
        """
        返回: {expiry: [(log_strike, iv), ...]}
        """
        market_ivs_by_expiry = {}
        
        for quote in option_quotes:
            expiry = quote['expiry']
            tau = (expiry - self.as_of).days / 365.25
            
            # 获取该到期日的远期价格
            forward = forwards.get(expiry)
            if forward is None:
                continue
            
            # 使用Jackel算法反算IV
            try:
                iv = implied_volatility_from_a_transformed_rational_guess(
                    price=quote['price'],
                    F=forward,
                    K=quote['strike'],
                    T=tau,
                    q=1.0 if quote['is_call'] else -1.0
                )
                
                # 只保留有效的IV
                if iv > 0 and iv < 2.0:  # 合理范围：0-200%
                    k = np.log(quote['strike'] / forward)
                    
                    if expiry not in market_ivs_by_expiry:
                        market_ivs_by_expiry[expiry] = []
                    market_ivs_by_expiry[expiry].append((k, iv))
                    
            except Exception as e:
                # Jackel算法在某些极端情况下可能失败
                print(f"Warning: Failed to compute IV for strike {quote['strike']}: {e}")
                continue
        
        return market_ivs_by_expiry