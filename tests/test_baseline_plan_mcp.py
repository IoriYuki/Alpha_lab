"""Official SDK checks for independent, opt-in local baseline-plan admission.

Run with python3 -I -B tests/test_baseline_plan_mcp.py after building the release.
ALPHALAB_PRIOR_BASELINE_PLAN_BINARY enables the actual older-binary negative check.
No models, owner grants, services, production state or network are required.
"""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
BINARY = Path(os.environ.get("ALPHALAB_TEST_BINARY",ROOT / "target/release/alpha-lab")).resolve()
FIXTURE = ROOT / "examples/research/baseline/plan.synthetic.json"
BASE = {"research_pit_ic","research_portfolio_replay"}
LOCAL_READ = {"check_data_admission","list_datasets"}
SOURCES = {
    "universe_query_sha256":"examples/research/universe/query.synthetic.json",
    "snapshot_sha256":"examples/research/asof/snapshot.synthetic.json",
    "roster_sha256":"examples/research/universe/roster.synthetic.json",
    "rdagent_dockerfile_sha256":"third_party/rdagent/qlib.Dockerfile",
    "rights_evidence_sha256":"examples/research/source-admission/rights.synthetic.json",
    "historical_membership_evidence_sha256":"examples/research/source-admission/historical-membership.synthetic.json",
}


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def snapshot(root):
    return {str(path.relative_to(root)):None if path.is_dir() else sha(path.read_bytes()) for path in root.rglob("*")}


class BaselinePlanMcpTests(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def client(self, *, flag="1", component=False, read=False, binary=BINARY):
        environment = {"PATH":"/no-baseline-plan-python-or-tools"}
        if flag is not None:
            environment["ALPHALAB_BASELINE_PLAN_TOOLS"] = flag
        if component:
            environment["ALPHALAB_BASELINE_TOOLS"] = "1"
        if read:
            environment["ALPHALAB_RESEARCH_READ_TOOLS"] = "1"
        with tempfile.TemporaryDirectory(prefix="alphalab-baseline-plan-sdk-") as directory:
            work = Path(directory)
            (work / "preserved-state").write_bytes(b"Not a database; baseline checks must leave this untouched")
            before = snapshot(work)
            parameters = StdioServerParameters(command=sys.executable,
                args=["-I","-B",str(SERVER),"--binary",str(binary)],env=environment,cwd=work)
            with tempfile.TemporaryFile(mode="w+",encoding="utf-8") as log:
                async with stdio_client(parameters,errlog=log) as (reader,writer):
                    async with ClientSession(reader,writer,read_timeout_seconds=timedelta(seconds=20)) as session:
                        await session.initialize()
                        yield session
            self.assertEqual(snapshot(work),before)

    def unwrap(self, reply):
        self.assertFalse(reply.isError,reply.content)
        self.assertEqual([json.loads(item.text) for item in reply.content if item.type == "text"],[reply.structuredContent])
        return reply.structuredContent

    def direct(self, raw):
        with tempfile.TemporaryDirectory(prefix="alphalab-baseline-plan-cli-") as directory:
            work = Path(directory)
            state = work / "preserved-state"
            state.write_bytes(b"Must not open a control-plane database")
            before = snapshot(work)
            process = subprocess.run([str(BINARY),"--state",str(state),"research-baseline-plan"],input=raw,
                capture_output=True,timeout=15,cwd=work,env={"PATH":"/no-baseline-plan-python-or-tools"})
            self.assertEqual(process.returncode,0,process.stderr.decode(errors="replace"))
            self.assertEqual(snapshot(work),before)
            return json.loads(process.stdout)

    async def test_exact_independent_flag_and_annotations(self):
        for flag,component,read,extra in (
            (None,False,False,set()),("0",False,False,set()),("true",False,False,set()),
            (None,True,False,{"compare_upstream_fixture"}),
            (None,False,True,LOCAL_READ),
            ("1",False,False,{"check_baseline_plan"}),
            ("1",True,True,{"check_baseline_plan","compare_upstream_fixture"}|LOCAL_READ),
        ):
            async with self.client(flag=flag,component=component,read=read) as session:
                tools = {item.name:item for item in (await session.list_tools()).tools}
                self.assertEqual(set(tools),BASE|extra)
                if "check_baseline_plan" in tools:
                    item = tools["check_baseline_plan"]
                    self.assertIs(item.annotations.readOnlyHint,True)
                    self.assertIs(item.annotations.idempotentHint,True)
                    self.assertIs(item.annotations.destructiveHint,False)
                    self.assertIs(item.annotations.openWorldHint,False)
                    self.assertIs(item.inputSchema["additionalProperties"],False)

    async def test_actual_two_modes_missing_and_mismatch_remain_unexecuted(self):
        raw_default = FIXTURE.read_bytes()
        original = json.loads(raw_default)
        before = {relative:(ROOT / relative).read_bytes() for relative in SOURCES.values()}
        async with self.client() as session:
            default = self.unwrap(await session.call_tool("check_baseline_plan",{}))
            self.assertEqual(default,self.direct(raw_default))
            self.assertEqual(default["input_sha256"],sha(raw_default))
            self.assertEqual(default["plan_sha256"],sha(canonical(original)))
            for mode,denominator in (("fixed_resource","cpu_seconds"),("fixed_attempts","attempts")):
                plan = deepcopy(original)
                plan.update(comparison_mode=mode,primary_denominator=denominator)
                output = self.unwrap(await session.call_tool("check_baseline_plan",{"plan":plan}))
                self.assertEqual(output,self.direct(canonical(plan)))
                self.assertEqual(output["status"],"matched")
                self.assertEqual(output["comparison_mode"],mode)
                self.assertEqual(output["primary_denominator"],denominator)
                self.assertEqual(output["input_sha256"],sha(canonical(plan)))
                self.assertEqual(output["source_hashes"],{key:sha(before[path]) for key,path in SOURCES.items()})
                self.assertIs(output["synthetic_only"],True)
                for key in ("controlled_study_executed","market_holdout_sealed","research_validated","deployment_permitted"):
                    self.assertIs(output[key],False)
                self.assertTrue(all(check["status"] == "pass" and check["reason"] is None for check in output["checks"]))
            mismatches = []
            wrong_pin = deepcopy(original)
            wrong_pin["arms"]["alphalab"]["engine"]["qlib_commit"] = "0" * 40
            mismatches.append(wrong_pin)
            wrong_denominator = deepcopy(original)
            wrong_denominator.update(comparison_mode="fixed_resource",primary_denominator="attempts")
            mismatches.append(wrong_denominator)
            forbidden_execution = deepcopy(original)
            forbidden_execution["arms"]["alphalab"]["budget"]["max_model_calls"] = 1
            mismatches.append(forbidden_execution)
            different_budget = deepcopy(original)
            different_budget["arms"]["alphalab"]["budget"]["max_cpu_seconds"] += 1
            mismatches.append(different_budget)
            different_window = deepcopy(original)
            different_window["arms"]["alphalab"]["windows"]["search"]["end_utc_s"] += 1
            mismatches.append(different_window)
            outside_history = deepcopy(original)
            outside_history["arms"]["alphalab"]["windows"]["holdout"]["end_utc_s"] = 401
            mismatches.append(outside_history)
            mismatches.append({"schema_version":1,"mode":"synthetic_baseline_plan"})
            for plan in mismatches:
                output = self.unwrap(await session.call_tool("check_baseline_plan",{"plan":plan}))
                self.assertEqual(output,self.direct(canonical(plan)))
                self.assertEqual(output["status"],"blocked")
                self.assertTrue(any(check["status"] == "blocked" for check in output["checks"]))
                self.assertIs(output["controlled_study_executed"],False)
                if plan == different_budget:
                    self.assertIn({"field":"/comparison/budget/max_cpu_seconds","status":"blocked",
                                   "reason":"arms_value_mismatch"},output["checks"])
                if plan == different_window:
                    self.assertIn({"field":"/comparison/windows/search/end_utc_s","status":"blocked",
                                   "reason":"arms_value_mismatch"},output["checks"])
                if plan == outside_history:
                    self.assertIn({"field":"/arms/alphalab/windows/holdout/historical_bounds","status":"blocked",
                                   "reason":"window_outside_historical_coverage"},output["checks"])
        self.assertEqual({relative:(ROOT / relative).read_bytes() for relative in before},before)

    async def test_unknown_arguments_types_and_forged_receipts_fail_closed(self):
        plan = json.loads(FIXTURE.read_bytes())
        invalid = ({"plan":None},{"plan":[]},{"plan":"/etc/passwd"},{"path":"/etc/passwd"},
                   {"plan":{**plan,"owner":"forged"}},{"plan":{**plan,"url":"https://example.invalid"}},
                   {"plan":{**plan,"approved":True}},{"plan":{**plan,"schema_version":True}},
                   {"plan":{**plan,"arms":[]}})
        async with self.client() as session:
            for arguments in invalid:
                reply = await session.call_tool("check_baseline_plan",arguments)
                self.assertTrue(reply.isError)
                self.assertIsNone(reply.structuredContent)
            self.unwrap(await session.call_tool("check_baseline_plan",{"plan":plan}))
        original = self.direct(canonical(plan))
        variants = []
        for field in ("input","plan","source","mode","denominator","empty","truncated","unknown_check",
                      "duplicated_check","admission","authority"):
            bad = deepcopy(original)
            if field == "input": bad["input_sha256"] = "0"*64
            elif field == "plan": bad["plan_sha256"] = "0"*64
            elif field == "source": bad["source_hashes"]["snapshot_sha256"] = "0"*64
            elif field == "mode": bad["comparison_mode"] = "fixed_attempts" if plan["comparison_mode"] == "fixed_resource" else "fixed_resource"
            elif field == "denominator": bad["primary_denominator"] = "attempts" if plan["primary_denominator"] == "cpu_seconds" else "cpu_seconds"
            elif field == "empty": bad["checks"] = []
            elif field == "truncated": bad["checks"] = bad["checks"][:1]
            elif field == "unknown_check": bad["checks"][0]["field"] = "/arbitrary_claim"
            elif field == "duplicated_check": bad["checks"][-1] = bad["checks"][0]
            elif field == "admission": bad["admissions"]["alphalab"]["query_sha256"] = "0"*64
            else: bad["controlled_study_executed"] = True
            variants.append(bad)
        with tempfile.TemporaryDirectory(prefix="alphalab-baseline-plan-negative-") as directory:
            work = Path(directory)
            response = work / "response.json"
            executable = work / "response-fixture"
            executable.write_text("#!"+sys.executable+"\nfrom pathlib import Path\nimport sys\n"
                                  "sys.stdout.buffer.write(Path("+repr(str(response))+").read_bytes())\n")
            executable.chmod(0o700)
            async with self.client(binary=executable) as session:
                for bad in variants:
                    response.write_text(json.dumps(bad))
                    result = await session.call_tool("check_baseline_plan",{"plan":plan})
                    self.assertTrue(result.isError)
                    self.assertIsNone(result.structuredContent)
                response.write_text(json.dumps(original))
                self.assertEqual(self.unwrap(await session.call_tool("check_baseline_plan",{"plan":plan})),original)

    @unittest.skipUnless(os.environ.get("ALPHALAB_PRIOR_BASELINE_PLAN_BINARY"),"optional actual pre-command executable")
    async def test_old_binary_reports_explicit_unavailability(self):
        prior = Path(os.environ["ALPHALAB_PRIOR_BASELINE_PLAN_BINARY"]).resolve()
        async with self.client(binary=prior) as session:
            result = await session.call_tool("check_baseline_plan",{})
            self.assertTrue(result.isError)
            self.assertIn("unavailable in the configured Rust executable",result.content[0].text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
