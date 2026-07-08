from ..domain.models import Fill

class CostModel:
    def __init__(self, commission_per_contract=1.0, slippage_bps=0.0, commission_multiplier=True):
        self.cpc = commission_per_contract; self.sb = slippage_bps; self.cm = commission_multiplier

    def apply(self, fill, multiplier=1.0):
        q = abs(fill.quantity)
        fee_mult = multiplier if self.cm else 1.0
        fee = self.cpc * q * fee_mult
        slip_per_unit = fill.fill_price * (self.sb/10000)
        signed_slip = slip_per_unit if fill.side == "BUY" else -slip_per_unit
        adjusted_price = fill.fill_price + signed_slip
        slip = abs(slip_per_unit) * q * multiplier
        return Fill(order_id=fill.order_id, instrument_id=fill.instrument_id, side=fill.side, quantity=fill.quantity, fill_price=adjusted_price, timestamp=fill.timestamp, fee=fee, slippage=slip, extra=fill.extra)
