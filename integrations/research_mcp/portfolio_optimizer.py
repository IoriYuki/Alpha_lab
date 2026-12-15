"""Verify the fixed optimizer protocol before exposing any Rust fields to MCP."""
import hashlib
import json
import math

PROTOCOL = "examples/research/portfolio-optimizer/protocol.synthetic.json"
PIN = "82e7007c8eb570693342d237617f90132dc7d09eb92ed55fdf01346da57df287"

# Only immutable inputs, simulated fills, a possible fill rejection, and the
# Qlib Position proof. Never pin a solver vector, decision or performance field.
EVIDENCE = {
    "fee_shortfall": "975c07e31729407f836621b66a426ebda1152441ee6ce1974754a27e6736d3e3",
    "gmv": "3255e1f941ecedcf27cb545d15c31a22f538d8c993af0826e5c474571b907f74",
    "infeasible": "4ed0d11e7f545cd6f37370fdc3417071901629992d85ff533567e0117e6b46c4",
    "late_quote": "826736d3aeba4d78c43c080e626f70b0261bede6b93a4ce27e896533af4e5e8e",
    "mvo": "577ddaef6ca08811c7e5cbc475c5a01533dd4aae84f0f53bd3f143725470ffa3",
    "tight_concentration": "d77e8368635cc93b2c80f6a19ae832de8a97904c8c42a68f39071492113f1914",
    "tight_turnover": "63c9fb355d4e624e0cba8fcf7ae7e20ff229d9f5bfc00a4ec23ecc4b9d2028dc",
    "zero_capacity": "5717711d235bdec4c86242c54e9fa794237578964b083c2f2266bb38120b1992",
}
WORKER = "13201d386fd6f5feecf79cf7633da7ae4077ca08859d67febeb06b2731b0a502"
VERSIONS = {"python": "3.12.14", "numpy": "2.3.5", "pandas": "2.2.3", "scipy": "1.17.0"}
BASE_SHA = "c299274d1343c3551306a71e1269ae2ee9c958f44d91c318262fe8dc35baa26c"
SOURCE_SHA = "283cb365211731a7a92487b80a0938c5229926dac6034033838fb0759c81edb5"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def require(ok):
    if not ok:
        raise ValueError("Unbound portfolio optimization receipt")


def check_definition(definition):
    """Bind the single approval to the solver, its environment and the fixed preflight."""
    env = definition.environment
    require(env["declared_versions"] == VERSIONS)
    require(env["execution_version_policy"] == "exact_optimizer_if_invoked_ledger_versions_unreported")
    require(digest({k: v for k, v in env.items() if k != "sha256"}) == env["sha256"])
    require(hashlib.sha256(env["requirements_text"].encode()).hexdigest() == env["requirements_sha256"]
            == "4295aa4a268fce94fef371ed839adf1d11243566f4fd5102844ab3b5eebc30da")
    sources = {row["path"]: row["sha256"] for row in env["worker_sources"]}
    require(len(sources) == len(env["worker_sources"]))
    require(sources["third_party/qlib/qlib/contrib/strategy/optimizer/base.py"] == BASE_SHA)
    require(sources["third_party/qlib/qlib/contrib/strategy/optimizer/optimizer.py"] == SOURCE_SHA)
    require(sources["workers/qlib_optimizer/adapter.py"] ==
            "df93762cd0cf7a56c05f7b83f680641b0179f2fb8f1235677e6f1ec75d97fdd1")
    policy = definition.policy["manifest"]
    require(digest(policy) == definition.policy["sha256"] and policy["fixture"] == definition.fixture)
    require(policy["question_sha256"] == hashlib.sha256(definition.question.encode()).hexdigest())
    require(policy["code_sha256"] == definition.code["sha256"] == digest(definition.code["manifest"]))
    require(policy["environment_sha256"] == env["sha256"] and policy["budget_units"] == 1)
    request = definition.preflight["request"]
    require(request["profile"]["strategy"] == "portfolio_long_only")
    require(request["bindings"] == dict(code_sha256=definition.code["sha256"],
                                        data_sha256=definition.inputs["sha256"],
                                        protocol_sha256=definition.policy["sha256"]))
    require(definition.execution_admission["scientific_execution_permitted"] is False)
    require(definition.execution_admission["requires_store_approval_and_budget_reservation"] is True)


def check_limits(fixture, manifest, component):
    """A timed-out solve costs one invocation and cannot have a ledger or an allocation."""
    require(manifest.error != component.CAMPAIGN_EVIDENCE_MISMATCH)
    limited = manifest.error in component.LIMIT_ERRORS
    if limited:
        require(manifest.status == "failed" and manifest.result_sha256 is None)
        require(fixture != "optimizer_infeasible_v1")
    elif manifest.status not in ("succeeded", "blocked") or fixture == "optimizer_infeasible_v1":
        return
    require(manifest.resource_usage is not None and manifest.work_units == 1)
    workers = manifest.resource_usage.subprocesses
    require(len(workers) == (1 if limited else 2))
    component.check_worker_limits(workers[0].model_dump(), WORKER, manifest.error)


def weight_change(weights, job):
    # Preserve Rust's ordered additions for this displayed binary64 field.
    # Python 3.12 sum() compensates rounding. Hard limits use integer amounts.
    change = 0.0
    for w, prior in zip(weights, job["positions_minor"], strict=True):
        change += abs(w - prior / job["nav_minor"])
    return change


def verify_proposal(proposal, inputs, case):
    job = inputs["solver_input"]
    w = proposal["weights"]
    require(type(w) is list and len(w) == 3 and all(type(x) is float and 0 < x < 1 for x in w))
    require(abs(sum(w) - 1) <= 1e-9 and max(w) * 10000 <= case["name_limit_bps"])
    change = weight_change(w, job)
    require(change * 10000 < case["turnover_limit_bps"])
    # Every feasible case here is interior. At a stationary point the three
    # partial derivatives must agree under the fully invested constraint.
    mvo = job["method"] == "mvo"
    penalty = job["model"]["mvo_lambda"] if mvo else 1
    gradients = [2 * penalty * s * x - (r if mvo else 0)
                 for x, s, r in zip(w, job["model"]["covariance_diagonal"], job["scores"], strict=True)]
    require(max(gradients) - min(gradients) <= 1e-6)
    lots = [math.floor(x * job["nav_minor"] / (price * inputs["lot_size"]))
            for x, price in zip(w, inputs["reference_marks_minor"], strict=True)]
    require(all(q in (0, 1) for q in lots) and any(lots))
    require(digest(proposal) == digest(dict(weights=w, whole_lots=lots, stock_weight_change=change)))
    return lots


def check_outcome(receipt, case):
    inputs, fills = receipt["inputs"], receipt["simulated_fills"]
    job = inputs["solver_input"]
    nav, limit = job["nav_minor"], case["turnover_limit_bps"]
    if inputs["pre_cash_minor"] * 10000 > nav * limit:
        require(receipt["proposal"] is None and "runtime" not in receipt and receipt["post_fee"] is None)
        return "turnover_infeasible"
    require(receipt["runtime"] == VERSIONS)
    lots = verify_proposal(receipt["proposal"], inputs, case)
    if receipt["failure"] is not None:
        require(receipt["post_fee"] is None)
        return receipt["failure"]["reason"]
    post = receipt["post_fee"]
    marks = [100, 50, case["c_ask_and_mark_minor"]]
    positions = [q * inputs["lot_size"] * price for q, price in zip(lots, marks, strict=True)]
    cash = fills[-1]["cash_after_minor"]
    after = cash + sum(positions)
    trades = [row for row in fills if row["period"] == 2]
    gross = sum(row["notional_minor"] for row in trades)
    weights = [amount / after for amount in positions]
    expected = dict(cash_minor=cash, positions_minor=positions, nav_minor=after, weights=weights,
                    marks_minor=marks, gross_turnover=gross / nav, stock_weight_change=weight_change(weights, job),
                    rebalance_notional_minor=gross, rebalance_fees_minor=sum(row["fee_minor"] for row in trades),
                    cumulative_fees_minor=sum(row["fee_minor"] for row in fills))
    require(digest(expected) == digest(post))
    if max(positions) * 10000 > case["name_limit_bps"] * after:
        return "post_fee_concentration"
    if gross * 10000 > limit * nav:
        return "executed_turnover"
    drift = sum(abs(p * nav - old * after) for p, old in zip(positions, job["positions_minor"], strict=True))
    return "post_fee_weight_change" if drift * 10000 > nav * after * limit else None


def project_receipt(receipt, read_source, case_id, capital_minor=None):
    raw = read_source(PROTOCOL, 65536)
    require(hashlib.sha256(raw).hexdigest() == PIN)
    plan = json.loads(raw)
    for slot, pin in plan["source_sha256"].items():
        data = read_source(f"examples/research/portfolio/{slot}.synthetic.json", 65536)
        require(hashlib.sha256(data).hexdigest() == pin)
    if capital_minor is None:
        return verify_receipt(receipt, plan, case_id)
    original = {k: v for k, v in receipt.items() if k != "capital_preview"}
    verify_receipt(original, plan, case_id)
    check_preview(receipt["capital_preview"], original, capital_minor)
    return receipt


def check_preview(preview, receipt, capital):
    """Reconcile cash, fees, lots and post-fee concentration without rerunning the allocator."""
    require(receipt["case"]["id"] in ("gmv", "mvo") and receipt["status"] == "computed")
    inputs = receipt["inputs"]
    prices = [p * inputs["lot_size"] for p in inputs["reference_marks_minor"]]
    reserve = min(capital, 15 + (capital * 10 + 9999) // 10000)
    job = dict(instruments=inputs["instruments"], weights=receipt["proposal"]["weights"],
               lot_prices_minor=prices, investable_minor=capital - reserve)
    lots = preview["proposed_lots"]
    expected = dict(scope="synthetic_cash_only_sizing", schema_version=1, capital_minor=capital,
                    engine="PyPortfolioOpt.DiscreteAllocation.greedy_portfolio",
                    engine_commit="a6638d2e06dae6f444fd022cfd4b3c528902a85b",
                    source_sha256="7b8204525ed2283dee7dd988f3912328b2ccd294e331652f0b28e08e4f81913f",
                    worker_sha256="19d74803a9b2ed41178e8809523187e3087417dd9ce174abe4b1a1e4c238227b",
                    worker_input_sha256=digest(job), runtime={k: v for k, v in VERSIONS.items() if k != "scipy"},
                    fee_reserve_minor=reserve, lot_size=inputs["lot_size"], lot_prices_minor=prices,
                    buy_fee_bps=10, minimum_fee_minor=5, proposed_lots=lots, status="blocked",
                    reason="no_initial_whole_lot", estimate=None, execution_checked=False,
                    capacity_checked=False, turnover_checked=False, order_submission_permitted=False,
                    synthetic_only=True, research_validated=False, deployment_permitted=False)
    first = [int(w * (capital - reserve) / p) for w, p in zip(job["weights"], prices, strict=True)]
    if any(first):
        require(type(lots) is list and len(lots) == 3)
        require(all(type(q) is int and q >= minimum for q, minimum in zip(lots, first, strict=True)))
        positions = [q * p for q, p in zip(lots, prices, strict=True)]
        require(sum(positions) <= capital - reserve)
        fees = [max(5, (amount * 10 + 5000) // 10000) if amount else 0 for amount in positions]
        nav = capital - sum(fees)
        require(sum(fees) <= reserve and nav >= sum(positions))
        if max(positions) * 10000 > nav * receipt["case"]["name_limit_bps"]:
            expected["reason"] = "post_fee_concentration"
        else:
            expected.update(status="estimated", reason=None, estimate=dict(
                instruments=job["instruments"], whole_lots=lots,
                quantities=[q * inputs["lot_size"] for q in lots], positions_minor=positions,
                fees_minor=fees, total_fees_minor=sum(fees), notional_minor=sum(positions),
                cash_minor=nav - sum(positions), nav_minor=nav))
    else:
        require(lots is None)
    require(digest(expected) == digest(preview))


def compare(receipt, left, right):
    """Cross-check the compact report against both separately verified owner records."""
    require(left["run_id"] != right["run_id"])
    summaries = []
    for raw in (left, right):
        attempt, = raw["attempts"]
        require(attempt["attempt"] == 1 and attempt["status"] == raw["status"])
        case = raw["definition"]["recipe"]["manifest"]["transformation"]["scenario"]["id"]
        outcome = raw["result"]
        summary = dict(run_id=raw["run_id"], fixture=raw["definition"]["fixture"], case=case,
                       status=raw["status"], attempt=1, spent_units=raw["budget"]["spent_units"],
                       definition_sha256=raw["definition_sha256"], manifest_sha256=raw["manifest_sha256"],
                       result_sha256=attempt["manifest"]["result_sha256"], reason=raw["error"],
                       proposal=None, post_fee=None, allocation_available=False, ledger_verified=False)
        if outcome is not None:
            summary.update(reason=outcome["reason"], proposal=outcome["proposal"], post_fee=outcome["post_fee"],
                           allocation_available=outcome["status"] == "computed", ledger_verified=True)
        summaries.append(summary)
    a, b = summaries
    reason, difference = None, None
    if not (a["allocation_available"] and b["allocation_available"]):
        reason = "allocation_unavailable"
    elif a["case"] == b["case"]:
        reason = "same_objective"
    elif (any(left["definition"][k]["sha256"] != right["definition"][k]["sha256"]
              for k in ("inputs", "code", "environment"))
          or left["result"]["inputs"]["derived_quotes_sha256"] != right["result"]["inputs"]["derived_quotes_sha256"]):
        reason = "comparison_basis_mismatch"
    else:
        fields = ("cash_minor", "nav_minor", "rebalance_fees_minor", "rebalance_notional_minor")
        difference = {k: b["post_fee"][k] - a["post_fee"][k] for k in fields}
    expected = dict(schema_version=1, scope="synthetic_optimizer_comparison", left=a, right=b,
                    status="not_comparable" if reason else "comparable", reason=reason,
                    right_minus_left=difference, synthetic_only=True, research_validated=False,
                    order_submission_permitted=False, deployment_permitted=False, out_of_sample_metrics=None)
    require(digest(expected) == digest(receipt))
    return expected


def verify_receipt(receipt, plan, case_id):
    """The caller pinned the plan and all seven originals on disk or in the archive."""
    case = {item["id"]: item for item in plan["cases"]}[case_id]
    facts = ["inputs", "simulated_fills", "failure", "ledger"]
    require(digest([receipt[k] for k in facts]) == EVIDENCE[case_id])
    reason = check_outcome(receipt, case)
    metadata = dict(schema_version=1, scope=plan["scope"], policy_version=plan["policy_version"],
                    protocol_sha256=PIN, provenance="RECONSTRUCTED_FROM_CHAT", case=case,
                    engine="qlib.contrib.strategy.optimizer.PortfolioOptimizer", engine_commit=plan["engine_commit"],
                    source_sha256=SOURCE_SHA, base_sha256=BASE_SHA,
                    worker_sha256=WORKER, synthetic_only=True, research_validated=False, deployment_permitted=False,
                    order_submission_permitted=False, out_of_sample_metrics=None, reason=reason,
                    status="blocked" if reason else "computed", result=None if reason else receipt["post_fee"])
    checked = {*facts, "proposal", "post_fee", "runtime"}
    require(digest({k: v for k, v in receipt.items() if k not in checked}) == digest(metadata))
    return receipt
