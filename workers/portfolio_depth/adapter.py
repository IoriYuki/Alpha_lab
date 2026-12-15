"""Offline top-of-book normalization and one IOC buy per synthetic instrument."""
import asyncio
import json
import sys
from importlib.metadata import version

from nautilus_trader.core.nautilus_pyo3 import (
    BookOrder, BookType, InstrumentId, OrderBook, OrderSide, Price, Quantity,
)
from openbb_core.provider.abstract.fetcher import Fetcher
from openbb_core.provider.standard_models.equity_nbbo import EquityNBBOData, EquityNBBOQueryParams


class FrozenQuote(Fetcher[EquityNBBOQueryParams, EquityNBBOData]):
    """OpenBB provider backed exclusively by the approved in-memory response."""

    require_credentials = False

    @staticmethod
    def transform_query(params):
        return EquityNBBOQueryParams.model_validate(params, strict=True)

    @staticmethod
    def extract_data(query, credentials, **kwargs):
        row = kwargs["row"]
        if credentials or query.symbol != row["instrument"]:
            raise ValueError("invalid frozen quote binding")
        return row["quote"]

    @staticmethod
    def transform_data(query, data, **kwargs):
        return EquityNBBOData.model_validate(data, strict=True)


def whole(value):
    number = int(str(value))
    if number <= 0 or str(number) != str(value):
        raise ValueError("expected a positive whole unit")
    return number


async def simulate(row, lot_size, tick):
    symbol = row["instrument"]
    quote = await FrozenQuote.fetch_data({"symbol": symbol}, row=row)
    # NBBO sizes count round lots. Nautilus quantities count individual shares.
    if not (quote.ask.is_integer() and quote.bid.is_integer() and
            0 < quote.bid < quote.ask and quote.ask_exchange == quote.bid_exchange == "AL"):
        raise ValueError("invalid synthetic top of book")
    top = quote.model_dump()
    top.update(ask=int(quote.ask), bid=int(quote.bid))
    book = OrderBook(InstrumentId.from_str(symbol + ".AL"), BookType.L2_MBP)
    second = row["second_ask"]
    levels = (
        (OrderSide.BUY, top["bid"], quote.bid_size),
        (OrderSide.SELL, top["ask"], quote.ask_size),
        (OrderSide.SELL, second["price_minor"], second["lots"]),
    )
    for seq, (side, price, lots) in enumerate(levels, 1):
        order = BookOrder(side, Price(whole(price), 0), Quantity(whole(lots) * lot_size, 0), seq)
        book.add(order, 0, seq, tick * 1_000_000_000)

    # simulate_fills does not consume the book. Never submit another order to this copy.
    fills = []
    if row["target_lots"]:
        order = BookOrder(OrderSide.BUY, Price(whole(row["limit_minor"]), 0),
                          Quantity(whole(row["target_lots"]) * lot_size, 0), 4)
        fills = [{"price_minor": whole(price), "quantity": whole(size)}
                 for price, size in book.simulate_fills(order)]
    return {"instrument": symbol, "normalized_quote": top, "fills": fills}


async def main():
    job = json.load(sys.stdin)
    versions = {name: version(name) for name in ("nautilus_trader", "openbb_core")}
    if versions != job["versions"]:
        raise ValueError("market-depth dependency drift")
    rows = [await simulate(row, job["lot_size"], job["tick"]) for row in job["rows"]]
    json.dump({"versions": versions, "rows": rows}, sys.stdout, allow_nan=False)


if __name__ == "__main__":
    asyncio.run(main())
