"""AlphaLab adapter for already validated, synthetic executed fills.

Append this file after position.py. It exposes run_ledger only: callers own the
fixed JSON protocol, input limits, resource limits and authorization boundary.
"""


class Order:
    """Minimal order shape consumed by the unmodified Position.update_order.

    This is an adapter, not Qlib's complete Order class. Direction constants match
    OrderDir at the same pinned commit: SELL=0 and BUY=1.
    """

    SELL = 0
    BUY = 1

    def __init__(self, stock_id, direction):
        self.stock_id = stock_id
        self.direction = direction


class _DisabledMarketData:
    @staticmethod
    def features(*_args, **_kwargs):
        raise RuntimeError("market_data_disabled")


# Kept only so the retained fill_stock_value method fails explicitly if invoked.
D = _DisabledMarketData()
_INSTRUMENT_PREFIX = "ALPHALAB::"


def run_ledger(initial_cash, fills):
    """Apply filled orders using Qlib's own cash and quantity update methods.

    Inputs are prevalidated by the caller. Each fill has instrument, side
    ('buy' or 'sell'), quantity, price and fee. Cash, price and fee use the same
    currency unit. No matching, fee estimation, funding or tradability rule is
    inferred here; Position uses its upstream default immediate cash settlement.
    """
    position = Position(cash=initial_cash, position_dict={})
    original_ids = {}
    ledger = []
    for fill in fills:
        if fill["side"] == "buy":
            direction = Order.BUY
        elif fill["side"] == "sell":
            direction = Order.SELL
        else:
            raise ValueError("invalid_side")

        # Qlib stores cash/account metadata beside stock IDs. Prefix every ID,
        # including IDs already containing the prefix, to preserve injectivity.
        stock_id = _INSTRUMENT_PREFIX + fill["instrument"]
        original_ids[stock_id] = fill["instrument"]
        order = Order(stock_id, direction)
        position.update_order(
            order,
            trade_val=fill["quantity"] * fill["price"],
            cost=fill["fee"],
            trade_price=fill["price"],
        )
        amounts = position.get_stock_amount_dict()
        ledger.append(
            {
                "cash": position.get_cash(),
                "positions": {
                    original_ids[code]: amount
                    for code, amount in sorted(amounts.items())
                },
            }
        )
    return ledger
