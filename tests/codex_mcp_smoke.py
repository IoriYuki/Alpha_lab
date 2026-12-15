"""Call both bundled synthetic examples through a local Codex App Server, without a model turn."""

import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"research_pit_ic", "research_portfolio_replay"}
CATALOG_TOOLS = {"search_factors", "get_factor", "get_replay_evidence"}
STUDY_FIXTURES = {"portfolio_study_baseline_v1", "portfolio_study_candidate_v1"}
GRID_FIXTURES = {"factor_grid_11_v1", "factor_grid_22_v1", "factor_grid_12_v1"}
EVIDENCE_TOOLS = {
    "researcher": ("get_run_status", "run_id"),
    "reviewer": ("get_audit_evidence", "review_id"),
}
EVIDENCE_ENV = ("ALPHALAB_EVIDENCE_URL", "ALPHALAB_EVIDENCE_TOKEN")


async def verify(profile, project, options):
    catalog_fixture, run_key = options.catalog_fixture, options.run_fixture
    audit_fixture, baseline = options.audit_fixture, options.baseline
    history_fixture, reads_fixture = options.history_fixture, options.reads_fixture
    use_history = bool(history_fixture or options.study_pair)
    use_components = bool(options.component_study or options.component_campaign)
    use_grid = bool(options.factor_grid or options.factor_grid_outcomes)
    use_runs = bool(run_key or use_history or reads_fixture or options.plan or use_grid or use_components or options.archived_orders)
    env = {"CODEX_HOME": str(profile), "PATH": os.environ["PATH"]}
    if options.evidence_read:
        env.update({name: os.environ[name] for name in EVIDENCE_ENV})
    if catalog_fixture:
        for name in ("CATALOG_URL", "CATALOG_READER_TOKEN"):
            env[name] = os.environ[name]
    if use_runs:
        for name in ("SYNTHETIC_RUN_URL", "SYNTHETIC_RUN_TOKEN"):
            env[name] = os.environ[name]
    if audit_fixture:
        for name in ("RESEARCH_AUDIT_URL", "RESEARCH_AUDITOR_TOKEN"):
            env[name] = os.environ[name]
    if baseline:
        env["ALPHALAB_BASELINE_TOOLS"] = "1"
    if options.optimizer:
        env["ALPHALAB_PORTFOLIO_OPTIMIZER_TOOLS"] = "1"
    if options.depth:
        env["ALPHALAB_PORTFOLIO_DEPTH_TOOLS"] = "1"
    if options.baseline_plan:
        env["ALPHALAB_BASELINE_PLAN_TOOLS"] = "1"
    if use_history:
        env["ALPHALAB_RESEARCH_HISTORY_TOOLS"] = "1"
    if use_grid:
        env["ALPHALAB_RESEARCH_GRID_TOOLS"] = "1"
    if use_components:
        env["ALPHALAB_COMPONENT_STUDY_TOOLS"] = "1"
    if reads_fixture or options.source_admission or options.order_audit or options.archived_orders:
        env["ALPHALAB_RESEARCH_READ_TOOLS"] = "1"
    if options.order_audit or options.archived_orders:
        env["ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS"] = "1"
    if options.plan:
        env["ALPHALAB_RESEARCH_PLANNING_TOOLS"] = "1"
    if options.cancel_draft:
        env["ALPHALAB_RESEARCH_CANCEL_TOOLS"] = "1"
        for name in ("SYNTHETIC_CANCEL_URL", "SYNTHETIC_CANCEL_TOKEN"):
            env[name] = os.environ[name]
    process = await asyncio.create_subprocess_exec(
        "codex", "app-server", "--listen", "stdio://",
        cwd=project, env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        limit=1024 * 1024,
    )
    request_id = 0

    async def send(frame):
        process.stdin.write(json.dumps(frame).encode() + b"\n")
        await process.stdin.drain()

    async def request(method, params):
        nonlocal request_id
        request_id += 1
        await send({"id": request_id, "method": method, "params": params})
        async with asyncio.timeout(50):
            while line := await process.stdout.readline():
                frame = json.loads(line)
                if "method" in frame:
                    if "id" in frame:
                        raise RuntimeError(f"Unexpected server request: {frame['method']}")
                    continue
                if frame.get("id") == request_id:
                    if "error" in frame:
                        if options.evidence_read or use_components or use_grid or options.archived_orders:
                            raise RuntimeError(f"App Server rejected {method}")
                        raise RuntimeError(f"{method}: {frame['error']}")
                    return frame["result"]
        raise RuntimeError(f"App Server closed the pipe during {method}")

    try:
        await request("initialize", {
            "clientInfo": {"name": "alphalab_mcp_smoke", "version": "1"},
            "capabilities": {"experimentalApi": True},
        })
        await send({"method": "initialized"})
        started = await request("thread/start", {
            "cwd": str(project), "ephemeral": True, "approvalPolicy": "never",
            "sandbox": "read-only", "modelProvider": "fixture",
        })
        thread = started["thread"]["id"]
        inventory = await request("mcpServerStatus/list", {"threadId": thread, "serverName": "alphalab"})
        servers = [s for s in inventory["data"] if s["name"] == "alphalab"]
        expected = TOOLS | (CATALOG_TOOLS if catalog_fixture else set())
        if use_runs:
            expected = expected | {"submit_research", "get_run_status"}
        if use_grid:
            expected |= {"get_factor_grid", "get_factor_grid_outcomes"}
        if use_components:
            expected |= {"get_component_comparison", "get_component_campaign"}
        if options.plan:
            expected.add("plan_research")
        if options.cancel_draft:
            expected.add("cancel_run")
        if reads_fixture or options.source_admission or options.order_audit or options.archived_orders:
            expected |= {"list_datasets", "check_data_admission"}
            if use_runs:
                expected.add("get_backtest_results")
        if options.order_audit or options.archived_orders:
            expected.add("inspect_portfolio_orders")
            if use_runs:
                expected.add("get_portfolio_order_evidence")
        if use_history:
            expected |= {"search_research", "compare_factors", "search_factor_history"}
        if audit_fixture:
            expected |= {"get_audit_evidence", "verify_research_attempt"}
        if baseline:
            expected |= {"compare_upstream_fixture"}
        if options.baseline_plan:
            expected.add("check_baseline_plan")
        if options.optimizer:
            expected.add("research_portfolio_optimize")
        if options.depth:
            expected.add("research_portfolio_depth")
        if options.evidence_read:
            role, evidence_id = options.evidence_read
            tool, argument = EVIDENCE_TOOLS[role]
            expected = {tool}
        if len(servers) != 1 or set(servers[0]["tools"]) != expected:
            if options.evidence_read or use_components or use_grid or options.archived_orders:
                raise RuntimeError("Unexpected owner or evidence role tool inventory")
            raise RuntimeError(f"Unexpected AlphaLab inventory: {[(s['name'], list(s['tools']), s.get('toolsError')) for s in servers]}")

        async def call(tool, arguments):
            response = await request("mcpServer/tool/call", {
                "threadId": thread, "server": "alphalab", "tool": tool, "arguments": arguments,
            })
            if response.get("isError"):
                raise RuntimeError(f"{tool} returned an MCP error")
            return response["structuredContent"]

        if options.evidence_read:
            receipt = await call(tool, {argument: evidence_id})
            assert receipt[argument] == evidence_id
            assert receipt["research_validated"] is False and receipt["deployment_permitted"] is False
            if role == "researcher":
                assert receipt["scope"] == "synthetic_research_run"
                assert receipt["definition"]["synthetic_only"] is True
                assert receipt["attempts"], "No archived attempt to read"
                archived = receipt["attempts"][-1]
            else:
                assert receipt["scope"] == "synthetic_independent_audit"
                assert receipt["synthetic_only"] is True
                archived = receipt
            summary = {
                "tools": sorted(expected), "run_id": receipt["run_id"],
                "definition_sha256": receipt["definition_sha256"],
                "manifest_sha256": archived["manifest_sha256"], "attempt": archived["attempt"],
                "model_turns": 0,
            }
            assert re.fullmatch(r"[0-9a-f]{32}", summary["run_id"])
            for name in ("definition_sha256", "manifest_sha256"):
                assert re.fullmatch(r"[0-9a-f]{64}", summary[name])
            assert type(summary["attempt"]) is int and 1 <= summary["attempt"] <= 30
            print(json.dumps(summary))
            return

        if options.depth:
            outcomes = []
            for case, scenario, capital, reason in (
                ("gmv", "reference", 4810, None),
                ("mvo", "reference", 6825, None),
                ("gmv", "reference", 10000, "executed_turnover"),
                ("gmv", "thin", 10000, "insufficient_liquidity"),
                ("gmv", "price_limit", 10000, "price_limit"),
                ("gmv", "reference", 4320, "insufficient_cash"),
                ("gmv", "late_quote", 10000, "incomplete_panel"),
                ("gmv", "missing_clock", 10000, "incomplete_panel"),
                ("gmv", "expired", 10000, "use_outside_licensed_window"),
            ):
                args = {"case": case, "scenario": scenario, "capital_minor": capital}
                receipt = await call("research_portfolio_depth", args)
                assert receipt["request"] == args and receipt["reason"] == reason
                assert (receipt["result"] is None) == (reason is not None)
                assert not any(receipt[k] for k in ("research_validated", "deployment_permitted",
                                                    "order_submission_permitted"))
                outcomes.append(receipt)
            print(json.dumps({"tools": sorted(expected), "depth": outcomes, "model_turns": 0}))
            return

        if options.optimizer:
            outcomes = {}
            for case in ("gmv", "mvo", "tight_turnover", "tight_concentration", "fee_shortfall",
                         "zero_capacity", "late_quote", "infeasible"):
                receipt = await call("research_portfolio_optimize", {"case": case})
                assert receipt["case"]["id"] == case and receipt["ledger"]["status"] == "verified"
                assert receipt["research_validated"] is False and receipt["deployment_permitted"] is False
                assert receipt["order_submission_permitted"] is False
                assert (receipt["result"] is not None) == (case in ("gmv", "mvo"))
                outcomes[case] = receipt
            sizing = {}
            for case in ("gmv", "mvo"):
                sized = await call("research_portfolio_optimize", {"case": case, "capital_minor": 10000})
                preview = sized.pop("capital_preview")
                assert preview["status"] == "estimated" and preview["execution_checked"] is False
                assert preview["order_submission_permitted"] is False and sized == outcomes[case]
                sizing[case] = preview
            print(json.dumps({"tools": sorted(expected), "optimizer": outcomes, "sizing": sizing, "model_turns": 0}))
            return
        if options.order_audit:
            binary_sha = hashlib.sha256(options.order_audit_binary.read_bytes()).hexdigest()
            receipt = await call("inspect_portfolio_orders", {})
            assert receipt["scope"] == "synthetic_order_constraint_audit" and receipt["status"] == "audited"
            assert receipt["policy_version"] == "fixed-order-denominator-v1" and receipt["synthetic_only"] is True
            for field in ("real_market_validated", "research_validated", "deployment_permitted"):
                assert receipt[field] is False
            assert receipt["summary"] == {
                "status_counts": {"filled": 12, "rejected": 1, "unknown": 1, "unreached": 4, "unassessed": 0},
                "confirmed_fill_fraction": {"numerator": 12, "denominator": 18}, "fully_known_fill_rate": None,
            }
            assert [case["id"] for case in receipt["cases"]] == ["reference", "zero_capacity", "missing_ask"]
            for case in receipt["cases"]:
                expected_statuses = ["filled"] * 6 if case["id"] == "reference" else (
                    ["filled"] * 3 + ["rejected" if case["id"] == "zero_capacity" else "unknown"] + ["unreached"] * 2)
                assert [row["status"] for row in case["orders"]] == expected_statuses
                assert [row["ordinal"] for row in case["orders"]] == list(range(1, 7))
                assert case["fully_known_fill_rate"] == ({"numerator": 6, "denominator": 6} if case["id"] == "reference" else None)
                for row in case["orders"]:
                    if row["status"] != "filled":
                        assert all(row[name] is None for name in ("quantity", "price_minor", "fee_minor", "cash_after_minor"))
                    if row["status"] == "unreached":
                        assert row["reason"] == "earlier_order_blocked" and row["evidence_sha256"] is None
                    if row["status"] == "unknown":
                        assert row["reason"] == "incomplete_panel" and re.fullmatch(r"[0-9a-f]{64}", row["evidence_sha256"])
            assert hashlib.sha256(options.order_audit_binary.read_bytes()).hexdigest() == binary_sha
            print(json.dumps({"tools": sorted(expected), "order_audit": receipt, "binary_sha256": binary_sha,
                              "opt_in_flags": ["ALPHALAB_RESEARCH_READ_TOOLS", "ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS"],
                              "model_turns": 0, "credentials_forwarded": False}))
            return

        if options.archived_orders:
            run_id, attempt = options.archived_orders
            receipt = await call("get_portfolio_order_evidence", {"run_id": run_id, "attempt": attempt})
            assert receipt["scope"] == "synthetic_archived_portfolio_orders"
            assert receipt["run_id"] == run_id and receipt["attempt"] == attempt
            assert receipt["fixture"] == "portfolio_v1" and receipt["attempt_status"] == "succeeded"
            assert receipt["coverage"] == "archived_fills" and receipt["synthetic_only"] is True
            for name in ("recomputed", "research_validated", "deployment_permitted"):
                assert receipt[name] is False
            for name in ("predeclared_intent_count", "unreached_count", "fully_known_fill_rate", "block", "error"):
                assert receipt[name] is None
            for name in ("definition_sha256", "approval_sha256", "manifest_sha256", "result_sha256", "inputs_sha256", "query_sha256"):
                assert re.fullmatch(r"[0-9a-f]{64}", receipt[name])
            orders = receipt["orders"]
            assert len(orders) == receipt["archived_fill_count"] == receipt["ledger"]["fill_count"] == 6
            assert [row["ordinal"] for row in orders] == list(range(1, 7))
            closing = [row for row in orders if row["period"] is None]
            assert len(closing) == 2 and all(row["side"] == "sell" and row["tick_utc_s"] == 600 for row in closing)
            assert orders[-1]["cash_after_minor"] == 2070
            print(json.dumps({"tools": sorted(expected), "archived_orders": receipt,
                              "opt_in_flags": ["ALPHALAB_RESEARCH_READ_TOOLS", "ALPHALAB_RESEARCH_ORDER_AUDIT_TOOLS"],
                              "model_turns": 0, "credential_scope": "owner_run_grant_only"}))
            return

        if options.baseline_plan:
            matched = await call("check_baseline_plan", {})
            plan = json.loads((ROOT / "examples/research/baseline/plan.synthetic.json").read_bytes())
            plan["arms"]["alphalab"]["budget"]["max_cpu_seconds"] += 1
            blocked = await call("check_baseline_plan", {"plan": plan})
            assert matched["status"] == "matched" and blocked["status"] == "blocked"
            for result in [matched, blocked]:
                assert result["synthetic_only"] is True
                assert result["controlled_study_executed"] is False and result["market_holdout_sealed"] is False
                assert result["research_validated"] is False and result["deployment_permitted"] is False
            print(json.dumps({"tools": sorted(expected), "matched": matched, "blocked": blocked, "model_turns": 0}))
            return

        if options.source_admission:
            outcomes = {}
            for tag, time, status in (("in_window", 300, "ready"), ("expired", 500, "blocked")):
                result = await call("check_data_admission", {"input": {
                    "mode": "synthetic_source_admission", "cutoff_utc_s": 300, "use_at_utc_s": time,
                }})
                assert result["scope"] == "synthetic_source_admission" and result["status"] == status
                assert result["synthetic_only"] is True and result["real_data_admitted"] is False
                assert result["research_validated"] is False and result["deployment_permitted"] is False
                outcomes[tag] = result
            print(json.dumps({"tools": sorted(expected), "results": outcomes, "model_turns": 0}))
            return

        if options.factor_grid:
            grid = await call("get_factor_grid", {"study_key": options.factor_grid})
            assert grid["synthetic_only"] is True
            assert grid["research_validated"] is False and grid["deployment_permitted"] is False
            print(json.dumps({"tools": sorted(expected), "factor_grid": grid}))
            return

        if options.factor_grid_outcomes:
            outcomes = await call("get_factor_grid_outcomes", {"study_key": options.factor_grid_outcomes})
            assert outcomes == await call("get_factor_grid_outcomes", {"study_key": options.factor_grid_outcomes})
            assert outcomes["scope"] == "synthetic_factor_grid_outcomes"
            assert outcomes["policy_version"] == "grid-outcomes-v1"
            assert outcomes["status"] in {"complete", "incomplete"}
            assert outcomes["audit_evidence"] in {"configured_snapshot", "not_configured"}
            assert outcomes["read_only"] is True and outcomes["synthetic_only"] is True
            assert outcomes["research_validated"] is False and outcomes["deployment_permitted"] is False
            assert outcomes["review_signature_created"] is False and outcomes["counts"]["http_submissions"] is None
            encoded = json.dumps({"tools": sorted(expected), "factor_grid_outcomes": outcomes, "model_turns": 0})
            assert env["SYNTHETIC_RUN_TOKEN"] not in encoded
            print(encoded)
            return

        if options.component_campaign:
            campaign = await call("get_component_campaign", {"campaign_key": options.component_campaign})
            assert campaign == await call("get_component_campaign", {"campaign_key": options.component_campaign})
            assert campaign["scope"] == "synthetic_ic_component_campaign"
            assert campaign["policy_version"] == "fixed-ic-component-campaign-v1"
            assert campaign["campaign_key"] == options.component_campaign
            assert campaign["limits"] == {"cpu_us": 5_000_000, "wall_ns": 15_000_000_000, "max_rounds_per_arm": 3}
            assert campaign["read_only"] is True and campaign["synthetic_only"] is True
            assert campaign["research_validated"] is False and campaign["deployment_permitted"] is False
            assert set(campaign["arms"]) == {"baseline", "current"}
            run_ids = set()
            for arm in campaign["arms"].values():
                assert arm["status"] == "ready" and arm["next_round"] == 3 and arm["can_submit_next"] is True
                assert [row["round"] for row in arm["rounds"]] == [1, 2, 3]
                first, second, last = arm["rounds"]
                assert [row["status"] for row in arm["rounds"]] == ["succeeded", "succeeded", "not_submitted"]
                for row in (first, second):
                    assert row["attempt"] == 1 and row["work_units"] == 1
                    assert re.fullmatch(r"[0-9a-f]{32}", row["run_id"])
                    run_ids.add(row["run_id"])
                    for field in ("definition_sha256", "manifest_sha256", "result_sha256"):
                        assert re.fullmatch(r"[0-9a-f]{64}", row[field])
                assert last["run_id"] is None and last["manifest_sha256"] is None
                for unit, total in (("cpu_us", 5_000_000), ("wall_ns", 15_000_000_000)):
                    assert first["allocated_" + unit] == total and first["spent_" + unit] > 0
                    assert second["allocated_" + unit] == total - first["spent_" + unit]
                    assert arm["spent_" + unit] == first["spent_" + unit] + second["spent_" + unit]
                    assert arm["remaining_" + unit] == total - arm["spent_" + unit] > 0
            assert len(run_ids) == 4
            encoded = json.dumps({"tools": sorted(expected), "component_campaign": campaign, "model_turns": 0})
            assert env["SYNTHETIC_RUN_TOKEN"] not in encoded
            print(encoded)
            return

        if options.component_study:
            comparison = await call("get_component_comparison", {"study_key": options.component_study})
            assert comparison == await call("get_component_comparison", {"study_key": options.component_study})
            assert comparison["scope"] == "synthetic_ic_component_comparison" and comparison["status"] == "matched"
            assert comparison["study_key"] == options.component_study and comparison["read_only"] is True
            assert comparison["synthetic_only"] is True and comparison["full_rdagent_workflow_executed"] is False
            assert comparison["research_validated"] is False and comparison["deployment_permitted"] is False
            assert comparison["policy_version"] in {"fixed-ic-component-comparison-v1", "fixed-ic-component-comparison-v2"}
            if comparison["policy_version"] == "fixed-ic-component-comparison-v2":
                assert comparison["worker_limits"] == {
                    "scope": "per_arm_numeric_worker", "cpu_seconds": 5, "wall_seconds": 15, "max_workers": 1,
                }
            else:
                assert "worker_limits" not in comparison
            assert comparison["budget"] == {"limit_units": 2, "spent_units": 2, "reserved_units": 0, "retries": 0}
            assert comparison["costs"] == {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0}
            arms = {}
            for name, fixture in (("baseline", "component_baseline_v1"), ("current", "component_current_v1")):
                arm = comparison["arms"][name]
                assert arm["fixture"] == fixture and arm["status"] == "succeeded" and arm["attempt"] == 1
                assert arm["budget"] == {"limit_units": 1, "spent_units": 1, "reserved_units": 0}
                assert re.fullmatch(r"[0-9a-f]{32}", arm["run_id"])
                for field in ("definition_sha256", "manifest_sha256", "result_sha256", "worker_sha256"):
                    assert re.fullmatch(r"[0-9a-f]{64}", arm[field])
                usage = arm["resource_usage"]
                assert usage["method"] == "linux_rusage_thread_wait4" and usage["wall_ns"] > 0
                assert type(usage["total_cpu_us"]) is int and usage["total_cpu_us"] >= 0
                arms[name] = {field: arm[field] for field in (
                    "run_id", "attempt", "status", "definition_sha256", "manifest_sha256", "result_sha256",
                    "engine_commit", "worker_sha256", "resource_usage",
                )}
            assert arms["baseline"]["run_id"] != arms["current"]["run_id"]
            assert len(comparison["periods"]) == 2
            for period in comparison["periods"]:
                for metric in ("pearson_ic", "rank_ic"):
                    assert period[metric]["absolute_difference"] <= 1e-12 and period[metric]["direction_match"] is True
            summary = {field: comparison[field] for field in (
                "scope", "policy_version", "status", "study_key", "study_instance_sha256", "plan_sha256", "input_sha256",
                "budget", "costs", "read_only", "full_rdagent_workflow_executed", "synthetic_only",
                "research_validated", "deployment_permitted",
            )}
            if "worker_limits" in comparison:
                summary["worker_limits"] = comparison["worker_limits"]
            summary["arms"] = arms
            encoded = json.dumps({"tools": sorted(expected), "component_study": summary, "model_turns": 0})
            assert env["SYNTHETIC_RUN_TOKEN"] not in encoded
            print(encoded)
            return

        if options.study_pair:
            base_id, candidate_id = options.study_pair
            pair = await call("compare_factors", {
                "left": {"run_id": base_id, "attempt": 1},
                "right": {"run_id": candidate_id, "attempt": 1},
            })
            assert pair["scope"] == "synthetic_paired_portfolio_comparison" and pair["status"] == "comparable"
            assert pair["research_validated"] is False and pair["deployment_permitted"] is False
            print(json.dumps({"tools": sorted(expected), "study_pair": pair}))
            return

        receipts = {}
        for tool in sorted(TOOLS):
            receipt = await call(tool, {})
            assert receipt["status"] == "computed" and receipt["synthetic_only"] is True
            assert receipt["research_validated"] is False and receipt["deployment_permitted"] is False
            receipts[tool] = receipt
        calc = receipts["research_pit_ic"]["calculation"]
        assert calc["observation_count"] == 3
        assert math.isclose(calc["periods"][0]["pearson_ic"], math.sqrt(12 / 13))
        assert calc["periods"][0]["rank_ic"] == 1
        result = receipts["research_portfolio_replay"]["result"]
        assert result["ending_cash_minor"] == 2070 and math.isclose(result["max_drawdown"], 0.105)
        risk_summary = {}
        if options.qlib_risk:
            enhanced = await call("research_portfolio_replay", {"qlib_risk": True})
            risk = enhanced.pop("qlib_risk")
            assert enhanced == receipts["research_portfolio_replay"]
            assert risk["status"] == "computed" and risk["synthetic_only"] is True
            assert risk["research_validated"] is False and risk["deployment_permitted"] is False
            assert risk["interval_count"] == 4 and risk["nav_minor"] == [2000, 1990, 1790, 1980, 2070]
            assert math.isclose(risk["metrics"]["max_drawdown"], result["max_drawdown"], abs_tol=1e-12)
            risk_summary = {"qlib_risk": risk, "model_turns": 0}
        if catalog_fixture:
            keyword, day = catalog_fixture
            search = await call("search_factors", {"keyword": keyword})
            ref = search["items"][0]["factor_ref"]
            factor = await call("get_factor", {"factor_ref": ref})
            replay = await call("get_replay_evidence", {"factor_ref": ref, "day": day})
            assert search["catalog_id"] == factor["catalog_id"] == replay["catalog_id"]
            assert factor["factor"]["factor_ref"] == ref
            assert replay["evidence"]["factor_ref"] == ref and replay["evidence"]["day"] == day
        run_summary = {}
        if run_key:
            if options.recipe in STUDY_FIXTURES:
                question = "Measure the fixed portfolio overlay after fees."
            elif options.recipe == "portfolio_v1":
                question = "Recover the synthetic portfolio calculation."
            else:
                question = "Recover the fixed weighted-difference factor and its IC."
            submitted = await call("submit_research", {
                "idempotency_key": run_key, "question": question,
                "fixture": options.recipe, "budget_units": 1,
            })
            saved = await call("get_run_status", {"run_id": submitted["run_id"]})
            assert saved["run_id"] == submitted["run_id"]
            assert saved["definition"]["fixture"] == options.recipe
            assert saved["definition_sha256"] == submitted["definition_sha256"]
            assert saved["research_validated"] is False and saved["deployment_permitted"] is False
            run_summary = {k: saved[k] for k in ("run_id", "definition_sha256", "status", "budget")}
        audit_summary = {}
        if options.plan:
            candidate = {
                "candidate_id": "clock-check", "fixture": "pit_ic_late_v1",
                "mechanism": "A late score cannot support the declared decision.",
                "falsifying_observation": "Every required score was already available at decision time.",
            }
            advice = await call("plan_research", {"budget_units": 1, "candidates": [candidate]})
            assert advice["action"] == "review_candidate_findings" and advice["execution_authorized"] is False
            assert advice["detail"]["candidates"][0]["action"] == "known_late_evidence_block"
            assert advice["detail"]["eligible_candidate_ids"] == []
            run_summary["planning_action"] = advice["detail"]["candidates"][0]["action"]
        if options.cancel_draft:
            run_id, definition_hash = options.cancel_draft
            cancellation = {"run_id": run_id, "definition_sha256": definition_hash, "expected_attempt": 0}
            cancelled = await call("cancel_run", cancellation)
            assert cancelled == await call("cancel_run", cancellation)
            assert cancelled["request_accepted"] and cancelled["run_terminal"] and cancelled["work_units"] == 0
            assert cancelled["execution_state"] == "never_started" and cancelled["execution_terminated"] is False
            run_summary["cancellation"] = {key: cancelled[key] for key in (
                "previous_status", "status", "execution_state", "work_units", "cancellation_sha256",
            )}
        if reads_fixture:
            run_id, attempt_text = reads_fixture
            attempt = int(attempt_text)
            catalog = await call("list_datasets", {})
            datasets = {item["fixture"]: item for item in catalog["datasets"]}
            assert set(datasets) == {"pit_ic_v1", "pit_ic_late_v1", "portfolio_v1", "weighted_difference_v1"} | STUDY_FIXTURES | GRID_FIXTURES
            assert catalog["real_data_catalog"] is False
            admission = await call("check_data_admission", {})
            assert admission["contract_status"] == "blocked" and admission["validated"] is False
            assert admission["metrics"] and all(value is None for value in admission["metrics"].values())
            saved = await call("get_run_status", {"run_id": run_id})
            entry, = [item for item in saved["attempts"] if item["attempt"] == attempt]
            archived = await call("get_backtest_results", {"run_id": run_id, "attempt": attempt})
            assert archived["definition_sha256"] == saved["definition_sha256"]
            assert archived["manifest_sha256"] == entry["manifest_sha256"]
            assert archived["result_sha256"] == entry["manifest"]["result_sha256"]
            assert archived["attempt"] == attempt and archived["fixture"] == options.recipe
            assert archived["attempt_status"] == "succeeded" and archived["recomputed"] is False
            assert archived["research_validated"] is False and archived["deployment_permitted"] is False
            if options.recipe == "weighted_difference_v1":
                period, = archived["result"]["calculation"]["periods"]
                assert period == entry["result"]["calculation"]["periods"][0]
                assert math.isclose(period["pearson_ic"], 19 / math.sqrt(364)) and period["rank_ic"] == 1
                measured = {"pearson_ic": period["pearson_ic"], "rank_ic": period["rank_ic"]}
            else:
                net_return = archived["result"]["result"]["net_return"]
                assert math.isclose(net_return, entry["result"]["result"]["net_return"])
                measured = {"net_return": net_return}
            run_summary["reads"] = {
                "datasets": sorted(datasets), "contract_status": admission["contract_status"],
                "manifest_sha256": archived["manifest_sha256"], "attempt": attempt, **measured,
            }
        if audit_fixture:
            review_id, definition, manifest = audit_fixture
            before = await call("get_audit_evidence", {"review_id": review_id})
            assert before["review_id"] == review_id and before["definition_sha256"] == definition
            assert before["manifest_sha256"] == manifest
            params = {"review_id": review_id, "definition_sha256": definition, "manifest_sha256": manifest}
            certified = await call("verify_research_attempt", params)
            latest = await call("get_audit_evidence", {"review_id": review_id})
            assert latest["verification_sha256"] == certified["verification_sha256"]
            assert latest["author_principal"] != latest["reviewer_principal"]
            assert certified["research_validated"] is False and certified["deployment_permitted"] is False
            audit_summary = {"audit_verdict": certified["verdict"], "review_status": latest["status"]}
        if baseline:
            compared = await call("compare_upstream_fixture", {})
            assert compared["status"] == "matched" and compared["research_validated"] is False
            audit_summary["component_comparison"] = compared["status"]
            measured = await call("compare_upstream_fixture", {"measure_resources": True})
            usage = measured.pop("resource_usage")
            assert measured == compared
            assert set(usage["arms"]) == {"baseline", "current"}
            assert all(arm["state"] == "exited" and arm["exit_code"] == 0 and arm["wall_ns"] > 0
                       for arm in usage["arms"].values())
            audit_summary["component_resource_usage"] = usage
        if history_fixture:
            question, run_a, run_b, blocked_run = history_fixture
            found = await call("search_research", {"query": question})
            assert {run_a, run_b}.issubset({row["run_id"] for row in found["matches"]})
            left = {"run_id": run_a, "attempt": 1}
            comparisons = []
            for right_id, expected_status in ((run_b, "comparable"), (blocked_run, "not_comparable")):
                pair = await call("compare_factors", {"left": left, "right": {"run_id": right_id, "attempt": 1}})
                assert pair["status"] == expected_status
                assert pair["research_validated"] is False and pair["deployment_permitted"] is False
                comparisons.append(pair["status"])
            run_summary["history"] = {"matches": len(found["matches"]), "comparisons": comparisons}
            anchor = {"run_id": run_a}
            exact = await call("search_factor_history", {"anchor": anchor})
            across = await call("search_factor_history", {"anchor": anchor, "match_on": "factor"})
            assert {run_a, run_b}.issubset({row["run_id"] for row in exact["matches"]})
            assert all(row["same_data_version"] for row in exact["matches"])
            assert across["identity"] == exact["identity"] and across["matching"]["automatic_reuse"] is False
            run_summary["factor_history"] = {
                "exact_attempts": len(exact["matches"]), "source_field_attempts": len(across["matches"]),
                "different_data_versions_seen": any(not row["same_data_version"] for row in across["matches"]),
                "factor_sha256": exact["identity"]["factor_sha256"],
                "data_version_sha256": exact["identity"]["data_version"]["sha256"],
            }
        print(json.dumps({"tools": sorted(expected), **run_summary, **audit_summary, **risk_summary, "pearson_ic": calc["periods"][0]["pearson_ic"],
                          "ending_cash_minor": result["ending_cash_minor"], "max_drawdown": result["max_drawdown"]}))
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            process.kill()
            await process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-fixture", nargs=2, metavar=("KEYWORD", "DAY"),
                        help="Also query an explicitly configured local synthetic catalog")
    parser.add_argument("--run-fixture", metavar="IDEMPOTENCY_KEY", help="Submit/read a synthetic run in the configured isolated service")
    parser.add_argument("--recipe", choices=("portfolio_v1", "weighted_difference_v1", *sorted(STUDY_FIXTURES)), default="portfolio_v1",
                        help="Fixed recipe for --run-fixture or --reads-fixture")
    parser.add_argument("--audit-fixture", nargs=3, metavar=("REVIEW_ID","DEFINITION_SHA","MANIFEST_SHA"),
                        help="Review a preassigned local synthetic attempt through the dedicated reviewer grant")
    parser.add_argument("--baseline", action="store_true", help="Check the pinned offline GitHub component comparison")
    parser.add_argument("--qlib-risk", action="store_true", help="Check the optional Qlib report on the bundled replay")
    parser.add_argument("--optimizer", action="store_true", help="Check the fixed Qlib sizing cases without a model turn")
    parser.add_argument("--depth", action="store_true", help="Check the optional offline two-level market environment")
    parser.add_argument("--history-fixture", nargs=4, metavar=("QUERY", "RUN_A", "RUN_B", "BLOCKED_RUN"),
                        help="Search pre-existing history and compare two matched-scope attempts and a blocked attempt")
    parser.add_argument("--study-pair", nargs=2, metavar=("BASELINE_RUN_ID","CANDIDATE_RUN_ID"),
                        help="Compare the two archived attempts from one synthetic portfolio study")
    parser.add_argument("--baseline-plan", action="store_true",
                        help="Check matched plans and a resource-budget mismatch in a local MCP session")
    parser.add_argument("--source-admission", action="store_true",
                        help="Check in-window and expired use evidence through the local MCP host")
    parser.add_argument("--order-audit", action="store_true",
                        help="Inspect the fixed synthetic order denominator without credentials; ALPHALAB_TEST_BINARY selects the executable")
    parser.add_argument("--archived-orders", nargs=2, metavar=("RUN_ID", "ATTEMPT"),
                        help="Read one successful archived portfolio_v1 attempt using only its owner's run grant")
    parser.add_argument("--factor-grid", metavar="STUDY_KEY",
                        help="Read the three declared weight settings from one owner's grid")
    parser.add_argument("--factor-grid-outcomes", metavar="STUDY_KEY",
                        help="Read owner-visible grid outcome and archived-review summaries without signing a review")
    parser.add_argument("--component-study", metavar="KEY",
                        help="Read two archived IC component attempts using only the owner run grant")
    parser.add_argument("--component-campaign", metavar="KEY",
                        help="Read two completed rounds per arm from an owner-scoped component campaign")
    parser.add_argument("--reads-fixture", nargs=2, metavar=("RUN_ID", "ATTEMPT"),
                        help="Check bundled dataset metadata, admission, and an existing owned result for --recipe")
    parser.add_argument("--plan", action="store_true", help="Ask for advice on the known late fixture using the owner grant")
    parser.add_argument("--cancel-draft", nargs=2, metavar=("DISPOSABLE_RUN_ID", "DEFINITION_SHA"),
                        help="Cancel an explicitly supplied disposable synthetic draft using its dedicated grant")
    parser.add_argument("--evidence-read", nargs=2, metavar=("ROLE", "ID"),
                        help="Read archived evidence with the researcher run grant or reviewer review grant")
    args = parser.parse_args()
    if args.depth and any(value for name, value in vars(args).items() if name not in ("depth", "recipe")):
        parser.error("Run --depth in a separate credential-free session")
    if args.optimizer and any(value for name, value in vars(args).items() if name not in ("optimizer", "recipe")):
        parser.error("Run --optimizer in a separate credential-free session")
    if args.qlib_risk and any(value for name, value in vars(args).items() if name not in ("qlib_risk", "recipe")):
        parser.error("Use --qlib-risk on the standalone synthetic replay smoke check")
    if args.archived_orders:
        if any((args.order_audit, args.source_admission, args.baseline_plan, args.study_pair, args.factor_grid,
                args.factor_grid_outcomes, args.component_study, args.component_campaign, args.catalog_fixture,
                args.run_fixture, args.audit_fixture, args.baseline, args.history_fixture, args.reads_fixture,
                args.plan, args.cancel_draft, args.evidence_read)):
            parser.error("Run --archived-orders in a separate owner-scoped session")
        run_id, attempt = args.archived_orders
        if not re.fullmatch(r"[0-9a-f]{32}", run_id) or not re.fullmatch(r"[1-9]|[12][0-9]|30", attempt):
            parser.error("--archived-orders requires a lowercase 32-digit hexadecimal run ID and attempt 1..30")
        args.archived_orders = (run_id, int(attempt))
        if any(not os.environ.get(name) for name in ("SYNTHETIC_RUN_URL", "SYNTHETIC_RUN_TOKEN")):
            parser.error("--archived-orders requires SYNTHETIC_RUN_URL and SYNTHETIC_RUN_TOKEN")
    if args.order_audit and any((args.source_admission, args.baseline_plan, args.study_pair, args.factor_grid,
            args.factor_grid_outcomes, args.component_study, args.component_campaign, args.catalog_fixture,
            args.run_fixture, args.audit_fixture, args.baseline, args.history_fixture, args.reads_fixture,
            args.plan, args.cancel_draft, args.evidence_read)):
        parser.error("Run --order-audit in a separate credential-free session")
    if args.evidence_read:
        role, evidence_id = args.evidence_read
        if role not in EVIDENCE_TOOLS or not re.fullmatch(r"[0-9a-f]{32}", evidence_id):
            parser.error("--evidence-read requires researcher or reviewer and a lowercase 32-digit hexadecimal ID")
        if any((args.source_admission, args.baseline_plan, args.study_pair, args.factor_grid, args.factor_grid_outcomes, args.component_study, args.component_campaign,
                args.catalog_fixture, args.run_fixture, args.audit_fixture, args.baseline,
                args.history_fixture, args.reads_fixture, args.plan, args.cancel_draft)):
            parser.error("--evidence-read requires a separate role-scoped session")
        if any(not os.environ.get(name) for name in EVIDENCE_ENV):
            parser.error("--evidence-read requires ALPHALAB_EVIDENCE_URL and ALPHALAB_EVIDENCE_TOKEN")
    if args.source_admission and args.baseline_plan:
        parser.error("Select one standalone check")
    if (args.source_admission or args.baseline_plan) and any((args.study_pair, args.factor_grid, args.factor_grid_outcomes, args.component_study, args.component_campaign, args.catalog_fixture,
            args.run_fixture, args.audit_fixture, args.baseline, args.history_fixture, args.reads_fixture,
            args.plan, args.cancel_draft)):
        parser.error("Run the selected check in a separate credential-free session")
    if sum(bool(value) for value in (args.study_pair, args.factor_grid, args.factor_grid_outcomes, args.component_study, args.component_campaign)) > 1:
        parser.error("Select one stored study per read-only session")
    if (args.study_pair or args.factor_grid or args.factor_grid_outcomes or args.component_study or args.component_campaign) and any((args.catalog_fixture, args.run_fixture, args.audit_fixture,
            args.baseline, args.history_fixture, args.reads_fixture, args.plan, args.cancel_draft)):
        parser.error("Stored studies are checked in a separate read-only session")
    if args.factor_grid_outcomes:
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,110}", args.factor_grid_outcomes):
            parser.error("--factor-grid-outcomes requires a valid study key of at most 110 characters")
        if any(not os.environ.get(name) for name in ("SYNTHETIC_RUN_URL", "SYNTHETIC_RUN_TOKEN")):
            parser.error("--factor-grid-outcomes requires SYNTHETIC_RUN_URL and SYNTHETIC_RUN_TOKEN")
    if args.component_study or args.component_campaign:
        key, length = (args.component_study, 108) if args.component_study else (args.component_campaign, 100)
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1," + str(length) + "}", key):
            parser.error("Component study or campaign key has invalid characters or length")
        if any(not os.environ.get(name) for name in ("SYNTHETIC_RUN_URL", "SYNTHETIC_RUN_TOKEN")):
            parser.error("Component reads require SYNTHETIC_RUN_URL and SYNTHETIC_RUN_TOKEN")
    registration = tomllib.loads((ROOT / ".codex/config.toml").read_text())["mcp_servers"]["alphalab"]
    if args.order_audit or args.archived_orders:
        args.order_audit_binary = Path(os.environ.get("ALPHALAB_TEST_BINARY", str(ROOT / "target/release/alpha-lab")))
        if not args.order_audit_binary.is_absolute() or not args.order_audit_binary.is_file():
            parser.error("ALPHALAB_TEST_BINARY must name an existing absolute executable")
        registration["args"] = [*registration["args"], "--binary", str(args.order_audit_binary)]
    if args.evidence_read:
        registration.pop("enabled_tools", None)
        registration["args"] = [*registration["args"], "--evidence-role", role]
        registration["env_vars"] = list(EVIDENCE_ENV)
    with tempfile.TemporaryDirectory(prefix="alphalab-codex-mcp-") as tmp:
        profile, project = Path(tmp) / "profile", Path(tmp) / "project"
        profile.mkdir()
        project.mkdir()
        (project / "integrations").symlink_to(ROOT / "integrations", target_is_directory=True)
        # Use the exact checked-in MCP registration, isolated from user auth and other servers.
        config = [
            'model_provider = "fixture"', 'model = "fixture"',
            '[model_providers.fixture]', 'name = "Unused local fixture"',
            'base_url = "http://127.0.0.1:9/v1"', 'wire_api = "responses"',
            '[mcp_servers.alphalab]',
        ]
        config += [f"{k} = {json.dumps(v)}" for k, v in registration.items()]
        (profile / "config.toml").write_text("\n".join(config) + "\n")
        asyncio.run(verify(profile, project, args))


if __name__ == "__main__":
    main()
