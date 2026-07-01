from ..domain.models import Fill

class CostModel:
    def __init__(self, commission_per_contract=1.0, slippage_bps=0.0):
        self.cpc = commission_per_contract; self.sb = slippage_bps

    def apply(self, fill):
        q = abs(fill.quantity)
        fee = self.cpc * q
        slip = fill.fill_price * (self.sb/10000) * q
        return Fill(order_id=fill.order_id, instrument_id=fill.instrument_id, side=fill.side, quantity=fill.quantity, fill_price=fill.fill_price, timestamp=fill.timestamp, fee=fee, slippage=slip)
