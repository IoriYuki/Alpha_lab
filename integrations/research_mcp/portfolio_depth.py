"""Check the fixed two-level proof before publishing an Agent-facing summary."""
import hashlib
import json


PIN = "3100fe6e546947aa1fcf8b7d2f9c4def74be0fd0cc36ef6d76cec8542a13366a"
WORKER = "40113b8ec550b8708ae0504abcad71394a349b3079dec36b87da58348ff53c52"
LOCK = "37377761eeb29b6856f2dc530b46074d18d0138822fd6fc1c5f6cf42bfdc6a72"


def admission(plan, market, scenario, digest):
    """Verify the exact panels selected by Rust, including missing clock evidence."""
    changes = plan["scenarios"][scenario]
    tick = plan["execution_utc_s"]
    rights = plan["rights"]
    use_at = changes.get("use_at_utc_s", tick)
    gate = dict(use_at_utc_s=use_at, cutoff_utc_s=tick, scope=rights["scope"], status="blocked", panels=[])
    if not rights["valid_from_utc_s"] <= use_at < rights["valid_until_utc_s"]:
        return gate, "use_outside_licensed_window"
    for row in market["rows"]:
        if row["instrument"] == plan["intervention_instrument"]:
            if "second_ask_lots" in changes:
                row["second_ask"]["lots"] = changes["second_ask_lots"]
            if "quote_received_at_utc_s" in changes:
                row["received_at_utc_s"] = changes["quote_received_at_utc_s"]
            if "second_received_at_utc_s" in changes:
                row["second_ask"]["received_at_utc_s"] = changes["second_received_at_utc_s"]
    gate["derived_market_sha256"] = digest(market)
    for second in (False, True):
        available, missing = [], []
        for row in market["rows"]:
            clocks = row["second_ask"] if second else row
            published, received = clocks["published_at_utc_s"], clocks["received_at_utc_s"]
            quote = row["quote"]
            fields = (dict(ask_minor=clocks["price_minor"], ask_lots=clocks["lots"]) if second else
                      dict(ask_minor=quote["ask"], ask_lots=quote["ask_size"],
                           bid_minor=quote["bid"], bid_lots=quote["bid_size"]))
            for field, value in fields.items():
                key = dict(instrument=row["instrument"], field=field, period_end_utc_s=tick)
                if None in (published, received) or max(published, received) > tick:
                    reason = "unknown_clock" if None in (published, received) else "no_visible_revision"
                    missing.append(dict(key=key, reason=reason))
                else:
                    available.append(dict(key=key, value=value, revision=1,
                                          published_at_utc_s=published, received_at_utc_s=received))
        gate["panels"].append(None if missing else digest(available))
        if missing:
            gate["missing"] = missing
            return gate, "incomplete_panel"
    gate["status"] = "eligible"
    return gate, None


def reconcile(plan, market, request, basis, digest):
    """Use the frozen ladder to check the fills, fees and ledger input independently."""
    preview = basis["capital_preview"]
    lot = market["lot_size"]
    tick = plan["execution_utc_s"]
    initial = cash = request["capital_minor"]
    changes = plan["scenarios"][request["scenario"]]
    positions, orders, journal, blocks = [], [], [], []
    gross = fees = 0
    for i, source in enumerate(market["rows"]):
        symbol, top, second = source["instrument"], source["quote"], source["second_ask"]
        mark = basis["inputs"]["reference_marks_minor"][i]
        offset = plan["limit_above_reference_minor"]
        if symbol == plan["intervention_instrument"]:
            offset = changes.get("limit_above_reference_minor", offset)
        limit = mark + offset
        requested = preview["estimate"]["whole_lots"][i]
        source.update(target_lots=requested, limit_minor=limit)
        executed, matched = [], []
        booked = 0
        remaining = requested
        for price, capacity in ((top["ask"], top["ask_size"]), (second["price_minor"], second["lots"])):
            if not remaining or price > limit:
                break
            lots = min(remaining, capacity)
            remaining -= lots
            quantity = lot * lots
            matched.append(dict(price_minor=price, quantity=quantity))
            cost = quantity * price
            fee = max(preview["minimum_fee_minor"], (cost * preview["buy_fee_bps"] + 5000) // 10000)
            if "insufficient_cash" in blocks or cash < cost + fee:
                if "insufficient_cash" not in blocks:
                    blocks.append("insufficient_cash")
                continue
            booked += lots
            gross += cost
            fees += fee
            cash -= cost + fee
            journal.append(dict(instrument=symbol, side="buy", quantity=quantity, price=price, fee=fee))
            executed.append(dict(instrument=symbol, side="buy", execution_utc_s=tick, price_minor=price,
                                 available_lots=capacity, filled_lots=lots, quantity=quantity,
                                 notional_minor=cost, fee_minor=fee, cash_after_minor=cash))
        reason = None
        if booked != requested:
            reason = ("insufficient_cash" if "insufficient_cash" in blocks else
                      "price_limit" if limit < second["price_minor"] else "insufficient_liquidity")
            if reason not in blocks:
                blocks.append(reason)
        positions.append(booked * lot * mark)
        orders.append(dict(instrument=symbol, limit_minor=limit, requested_lots=requested,
                           filled_lots=booked, cancelled_lots=requested - booked, reason=reason,
                           normalized_quote=top, second_ask=second, matched=matched, executed=executed))
    nav = cash + sum(positions)
    turnover_limit = basis["case"]["turnover_limit_bps"]
    if max(positions) * 10000 > nav * basis["case"]["name_limit_bps"]:
        blocks.append("post_fee_concentration")
    elif gross * 10000 > initial * turnover_limit:
        blocks.append("executed_turnover")
    elif sum(positions) * 10000 > nav * turnover_limit:
        blocks.append("post_fee_weight_change")
    job = dict(versions=plan["worker_versions"], lot_size=lot, tick=tick, rows=market["rows"])
    post = dict(cash_minor=cash, marked_positions_minor=positions, nav_minor=nav, notional_minor=gross,
                fees_minor=fees, slippage_minor=gross - sum(positions))
    estimate = preview["estimate"]
    change = dict(unfilled_at_marks_minor=estimate["notional_minor"] - sum(positions),
                  fee_change_minor=fees - estimate["total_fees_minor"], cash_change_minor=cash - estimate["cash_minor"])
    limits = dict(turnover_limit_bps=turnover_limit, name_limit_bps=basis["case"]["name_limit_bps"])
    book = dict(engine="NautilusTrader.OrderBook.simulate_fills", provider="OpenBB.FrozenQuote.fetch_data",
                versions=plan["worker_versions"], worker_input_sha256=digest(job), orders=orders,
                blocks=blocks, post_fee=post, limits=limits, versus_preview=change)
    ledger = dict(basis["ledger"], fill_count=len(journal),
                  input_sha256=digest({"initial_cash": initial, "fills": journal}))
    return book, ledger


def project_receipt(raw, read_source, optimizer, case, scenario, capital):
    def pinned(path, pin):
        data = read_source(path, 65536)
        optimizer.require(hashlib.sha256(data).hexdigest() == pin)
        return data

    root = "examples/research/portfolio-depth/"
    plan = json.loads(pinned(root + "protocol.synthetic.json", PIN))
    rights = plan["rights"]
    market = json.loads(pinned(root + "market.synthetic.json", rights["snapshot"]["sha256"]))
    pinned("examples/research/portfolio/roster2.synthetic.json", rights["roster"]["sha256"])
    pinned("workers/portfolio_depth/adapter.py", WORKER)
    pinned("workers/portfolio_depth/requirements.txt", LOCK)
    request = dict(case=case, scenario=scenario, capital_minor=capital)
    gate, reason = admission(plan, market, scenario, optimizer.digest)
    basis = book = ledger = result = None
    if reason is None:
        basis = optimizer.project_receipt(raw["basis"], read_source, case, capital)
        reason = basis["capital_preview"]["reason"]
        if reason is None:
            book, ledger = reconcile(plan, market, request, basis, optimizer.digest)
            if book["blocks"]:
                reason = book["blocks"][0]
            else:
                result = book["post_fee"]
    expected = dict(schema_version=1, scope=plan["scope"], provenance=plan["provenance"], synthetic_only=True,
                    protocol_sha256=PIN, worker_sha256=WORKER, requirements_sha256=LOCK,
                    market_sha256=rights["snapshot"]["sha256"], roster_sha256=rights["roster"]["sha256"],
                    request=request, admission=gate, basis=basis, book=book, ledger=ledger,
                    status="blocked" if reason else "computed", reason=reason, result=result,
                    research_validated=False, deployment_permitted=False, order_submission_permitted=False,
                    out_of_sample_metrics=None)
    optimizer.require(optimizer.digest(raw) == optimizer.digest(expected))
    # Keep the original one-lot result out of the Agent-facing execution summary.
    expected.pop("basis")
    expected["capital_preview"] = basis["capital_preview"] if basis else None
    expected["basis_sha256"] = optimizer.digest(basis) if basis else None
    return expected
