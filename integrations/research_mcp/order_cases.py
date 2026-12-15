"""Project a single fixed order or optimizer case from the original approved archive."""

import hashlib
import json
from typing import Any


SLOTS = ("query", "roster1", "roster2", "roster3", "scores", "quotes", "settlement", "protocol")


def frozen(definition: Any, audit: Any, optimizer: Any = None) -> tuple[dict, dict, dict]:
    """Check the archived protocol before interpreting its scenario or original documents."""
    docs = definition.inputs["documents"]
    protocol_path = optimizer.PROTOCOL if optimizer else audit.PROTOCOL_PATH
    pin = optimizer.PIN if optimizer else audit.PROTOCOL_SHA256
    if not isinstance(docs, list) or len(docs) != len(SLOTS):
        raise ValueError("incomplete order sources")
    original = {}
    for slot, item in zip(SLOTS, docs, strict=True):
        if not isinstance(item, dict) or not isinstance(item.get("content"), str):
            raise ValueError("invalid order source")
        raw = item["content"].encode()
        digest = hashlib.sha256(raw).hexdigest()
        path = protocol_path if slot == "protocol" else f"{audit.PORTFOLIO_PATH}/{slot}.synthetic.json"
        expected = {"slot": slot, "source": path, "encoding": "utf-8", "bytes": len(raw),
                    "sha256": digest, "embedded_source_sha256": digest, "content": item["content"]}
        if len(raw) > 65536 or audit.canonical_sha(item) != audit.canonical_sha(expected):
            raise ValueError("order source binding mismatch")
        original[slot] = raw
    protocol = original.pop("protocol")
    if hashlib.sha256(protocol).hexdigest() != pin:
        raise ValueError("order protocol changed")
    plan = json.loads(protocol)
    if ({slot: hashlib.sha256(raw).hexdigest() for slot, raw in original.items()} != plan["source_sha256"]
            or audit.canonical_sha(docs) != definition.inputs["sha256"]):
        raise ValueError("order originals do not match the protocol")
    prefix = "optimizer" if optimizer else "order"
    case, = [case for case in plan["cases"] if definition.fixture == f"{prefix}_{case['id']}_v1"]
    transformation = {"version": 1, "protocol_sha256": pin, "policy_version": plan["policy_version"],
                      "scenario": case}
    if optimizer:
        calculator = "asof::portfolio::optimizer::evaluate"
        transformation.update(kind="preregistered_portfolio_optimizer", worker_sha256=optimizer.WORKER,
                              cpu_seconds=5, wall_seconds=15)
        optimizer.check_definition(definition)
    else:
        calculator = "order_audit::execute_case"
        transformation.update(kind="preregistered_order_case", intent_count=len(plan["orders"]),
                              intents_sha256=audit.canonical_sha(plan["orders"]))
    expected = {"id": definition.fixture, "version": 1, "calculator": calculator,
                "inputs_sha256": definition.inputs["sha256"], "transformation": transformation}
    if (definition.budget_units != 1 or definition.environment["qlib_commit"] != plan["engine_commit"]
            or audit.canonical_sha(definition.recipe["manifest"]) != audit.canonical_sha(expected)
            or definition.recipe["sha256"] != audit.canonical_sha(expected)
            or definition.policy["manifest"]["recipe_sha256"] != definition.recipe["sha256"]
            or definition.execution_admission["units_per_attempt"] != 1):
        raise ValueError("order recipe binding mismatch")
    return plan, transformation, original


def project_definition(definition: Any, audit: Any, optimizer: Any = None) -> dict:
    plan, transformation, _ = frozen(definition, audit, optimizer)
    if optimizer:
        return {"optimizer_plan": {**transformation, "instruments": plan["instruments"], "model": plan["model"],
                                   "source_sha256": plan["source_sha256"]}}
    return {"order_plan": {**transformation, "orders": plan["orders"], "counting": plan["counting"],
                           "source_sha256": plan["source_sha256"]}}


def project_result(value: dict, definition: Any, status: str, audit: Any, optimizer: Any = None) -> dict:
    plan, transformation, original = frozen(definition, audit, optimizer)
    scenario = transformation["scenario"]
    replay_status = "computed" if status == "succeeded" else "blocked"
    if optimizer:
        if value["status"] != replay_status:
            raise ValueError("optimizer attempt and result disagree")
        return optimizer.verify_receipt(value, plan, scenario["id"])
    case = audit.Case.model_validate(value["case"])
    expected = {"schema_version": 1, "scope": "synthetic_preregistered_order_case",
                "provenance": "RECONSTRUCTED_FROM_CHAT", "protocol_sha256": audit.PROTOCOL_SHA256,
                "policy_version": plan["policy_version"], "intents_sha256": transformation["intents_sha256"],
                "status": replay_status, "case": case.model_dump(), "synthetic_only": True,
                "real_market_validated": False, "research_validated": False, "deployment_permitted": False}
    if (audit.canonical_sha(value) != audit.canonical_sha(expected)
            or case.replay_status != replay_status
            or any(getattr(case, key) != scenario[key] for key in ("id", "quotes_sha256", "query_sha256"))):
        raise ValueError("unbound order evidence")
    audit.validate_orders(case, plan, json.loads(original["query"]), json.loads(original["quotes"]))
    return expected


def check_worker(manifest: Any, fixture: str, audit: Any, optimizer: Any = None) -> None:
    usage = manifest.resource_usage
    if manifest.work_units != 1 or usage is None or manifest.error is not None:
        raise ValueError("missing order execution evidence")
    workers = [audit.WORKER_SHA256]
    if optimizer and fixture != "optimizer_infeasible_v1":
        workers.insert(0, optimizer.WORKER)
    for worker, pin in zip(usage.subprocesses, workers, strict=True):
        if worker.worker_sha256 != pin or worker.state != "exited" or worker.exit_code != 0:
            raise ValueError("unexpected Qlib worker or exit status")


def check_attempt(run: Any, audit: Any, optimizer: Any = None) -> None:
    """A single approved path cannot claim another attempt's completed worker."""
    if run.active_attempt is not None:
        status = "queued" if run.active_attempt.started_at is None else "running"
        if run.active_attempt.attempt != 1 or run.status != status:
            raise ValueError("invalid active order attempt")
    elif run.attempts:
        attempt, = run.attempts
        if run.status != attempt.status or attempt.spent_units != int(attempt.started_at is not None):
            raise ValueError("order status or charge mismatch")
        if run.status in ("succeeded", "blocked"):
            check_worker(attempt.manifest, run.definition.fixture, audit, optimizer)
    elif run.status not in ("awaiting_approval", "cancelled"):
        raise ValueError("order attempt missing")
    spent = int(run.status == "running") + sum(item.spent_units for item in run.attempts)
    if (run.budget.spent_units != spent or run.budget.reserved_units != int(run.status == "queued")
            or run.owner_budget.spent_units < spent or run.owner_budget.reserved_units < run.budget.reserved_units):
        raise ValueError("order budget mismatch")


def check_review(metrics: Any, evidence: Any, audit: Any, optimizer: Any = None) -> None:
    """Keep the independent reviewer distinct from an independent calculation method."""
    if metrics.method not in ("none", "controlled_recomputation_same_engine"):
        raise ValueError("unrecognized order verifier")
    if metrics.verdict != "matched":
        if not any(row.status == metrics.verdict for row in metrics.checks):
            raise ValueError("missing order review finding")
        return
    if metrics.method != "controlled_recomputation_same_engine" or evidence.result is None:
        raise ValueError("a matched review requires a completed replay")
    if optimizer:
        case = evidence.result
        observed = {"same_engine_identity": True, "optimizer_receipt_sha256": evidence.result_sha256}
        fields = ("reason", "proposal", "simulated_fills", "failure", "ledger", "post_fee", "result")
    else:
        case = evidence.result["case"]
        observed = {"same_engine_identity": True, "order_receipt_sha256": evidence.result_sha256}
        fields = ("orders", "status_counts", "ledger_proof", "confirmed_fill_fraction", "fully_known_fill_rate")
    observed.update((field, case[field]) for field in fields)
    if (len(metrics.checks) != len(observed) or {row.id for row in metrics.checks} != set(observed)
            or metrics.verified_metrics != [field for field in fields if case[field] is not None]):
        raise ValueError("incomplete or overstated order review")
    for row in metrics.checks:
        actual = audit.canonical_sha(observed[row.id])
        if (row.status != "matched" or audit.canonical_sha(row.expected) != actual
                or audit.canonical_sha(row.observed) != actual):
            raise ValueError("review finding differs from the archived result")
