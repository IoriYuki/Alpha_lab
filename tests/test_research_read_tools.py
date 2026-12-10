"""Official SDK + real Rust acceptance for opt-in read-only research tools.

Run: python3 -I -B tests/test_research_read_tools.py
All state, capabilities and transport fixtures are disposable and loopback-only.
No server implementation is imported; requests pass through MCP stdio.
ALPHALAB_PRIOR_SOURCE_ADMISSION_BINARY optionally selects a real older executable
for the source-admission unavailable-command compatibility check.
"""
from contextlib import asynccontextmanager
import copy
from datetime import timedelta
import hashlib
import importlib.util
import json
import math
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
BASE = {"research_pit_ic", "research_portfolio_replay"}
RUNS = {"submit_research", "get_run_status"}
LOCAL_READ = {"check_data_admission", "list_datasets"}
READ = LOCAL_READ | {"get_backtest_results"}
TOKEN = "f" * 64


def load_helper(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


history = load_helper("_read_history_fixture", ROOT / "tests/research_history_http.py")
transport = load_helper("_read_mock_fixture", ROOT / "tests/test_research_run_tools.py")


def snapshot(directory):
    return {str(path.relative_to(directory)): None if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
            for path in directory.rglob("*")}


class ResearchReadToolsTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        history.ResearchHistoryHttpTests.setUpClass()
        cls.binary = history.helper.ResearchRunsHttpTests.binary

    def setUp(self):
        self.fixture = history.ResearchHistoryHttpTests("test_literal_related_duplicate_questions_and_owner_isolation")
        self.fixture.setUp()
        self.h = self.fixture.h
        self.addCleanup(self.fixture.tearDown)

    @asynccontextmanager
    async def client(self, *, flag="1", origin=None, token=None, without_python=False, binary=None):
        with tempfile.TemporaryDirectory(prefix="alphalab-read-mcp-") as directory:
            work = Path(directory)
            (work / "preserve-state").write_bytes(b"Synthetic MCP working-directory sentinel")
            before = snapshot(work)
            environment = {"PATH":str(work / "no-python") if without_python else os.environ.get("PATH", os.defpath)}
            if flag is not None:
                environment["ALPHALAB_RESEARCH_READ_TOOLS"] = flag
            if origin is not None:
                environment["SYNTHETIC_RUN_URL"] = origin
            if token is not None:
                environment["SYNTHETIC_RUN_TOKEN"] = token
            parameters = StdioServerParameters(command=sys.executable,
                args=["-I","-B",str(SERVER),"--binary",str(binary or self.binary)],env=environment,cwd=work)
            with tempfile.TemporaryFile(mode="w+",encoding="utf-8") as diagnostics:
                async with stdio_client(parameters,errlog=diagnostics) as (reader,writer):
                    async with ClientSession(reader,writer,read_timeout_seconds=timedelta(seconds=40)) as session:
                        await session.initialize()
                        yield session
            self.assertEqual(snapshot(work),before,"read tools changed caller state or left runtime artifacts")

    def unwrap(self, response):
        self.assertFalse(response.isError, response.content)
        value = response.structuredContent
        self.assertIsInstance(value,dict)
        texts = [json.loads(item.text) for item in response.content if item.type == "text"]
        self.assertEqual(texts,[value])
        return value

    async def rejected(self, session, tool, body):
        response = await session.call_tool(tool,body)
        self.assertTrue(response.isError,"invalid input was accepted")
        await session.list_tools()
        return response

    def direct_cli(self, command, value=None):
        with tempfile.TemporaryDirectory(prefix="alphalab-read-cli-") as directory:
            work = Path(directory)
            state = work / "state-must-not-open"
            state.write_bytes(b"Readonly synthetic CLI state sentinel")
            before = snapshot(work)
            result = subprocess.run([str(self.binary),"--state",str(state),command],
                input=b"" if value is None else json.dumps(value,ensure_ascii=False,separators=(",", ":")).encode(),
                capture_output=True,timeout=30,cwd=work,env={"PATH":str(work / "no-python")})
            self.assertEqual(result.returncode,0,result.stderr.decode(errors="replace"))
            self.assertEqual(snapshot(work),before)
            return json.loads(result.stdout)

    async def test_exact_opt_in_and_owner_configuration_inventory(self):
        for flag, origin, token, expected in (
            (None,None,None,BASE),("0",None,None,BASE),("true",None,None,BASE),
            ("1",None,None,BASE|LOCAL_READ),
            ("1","https://example.invalid",TOKEN,BASE|LOCAL_READ),
            ("1","http://127.0.0.1:1",None,BASE|LOCAL_READ),
            ("0","http://127.0.0.1:1",TOKEN,BASE|RUNS),
            ("1","http://127.0.0.1:1",TOKEN,BASE|RUNS|READ),
        ):
            with self.subTest(flag=flag,configured=origin is not None,has_token=token is not None):
                async with self.client(flag=flag,origin=origin,token=token) as session:
                    tools = {tool.name:tool for tool in (await session.list_tools()).tools}
                    self.assertEqual(set(tools),expected)
                    for name in expected & READ:
                        self.assertIs(tools[name].annotations.readOnlyHint,True)
                        self.assertIs(tools[name].annotations.destructiveHint,False)
                        self.assertIs(tools[name].annotations.idempotentHint,True)
                        self.assertIs(tools[name].annotations.openWorldHint,False)
                        self.assertIs(tools[name].inputSchema["additionalProperties"],False)

    async def test_admission_is_exact_rust_contract_with_unknown_metrics_and_no_state(self):
        default = json.loads((ROOT / "examples/research/draft.synthetic.json").read_text())
        complete = copy.deepcopy(default)
        complete["assertions"] = {key:"pass" for key in complete["assertions"]}
        complete["bindings"] = {key:"a"*64 for key in complete["bindings"]}
        failed = copy.deepcopy(complete)
        failed["assertions"]["license"] = "fail"
        async with self.client(without_python=True) as session:
            for input_value, expected, arguments in ((default,"data_blocked",{}),
                    (complete,"research_candidate",{"input":complete}),(failed,"validation_failed",{"input":failed})):
                value = self.unwrap(await session.call_tool("check_data_admission",arguments))
                self.assertEqual(value,self.direct_cli("research-evaluate",input_value))
                self.assertEqual(value["scope"],"synthetic_contract_check")
                self.assertEqual(value["status"],expected)
                self.assertIs(value["validated"],False)
                self.assertIs(value["deployment_permitted"],False)
                self.assertEqual(len(value["metrics"]),6)
                self.assertTrue(all(item is None for item in value["metrics"].values()))
            for args in ({"input":None},{"input":[]},{"input":"/etc/passwd"},{"path":"/etc/passwd"},
                         {"input":{**default,"validated":True}},
                         {"input":{**default,"metrics":{"net_return":1}}},
                         {"input":{**default,"candidate":{"id":"too-large","hypothesis":"x"*66000}}}):
                await self.rejected(session,"check_data_admission",args)
            self.unwrap(await session.call_tool("check_data_admission",{}))

    def direct_source_admission(self, use_at, cutoff):
        query_raw = (ROOT / "examples/research/universe/query.synthetic.json").read_bytes()
        query = json.loads(query_raw)
        if query["cutoff_utc_s"] != cutoff:
            query["cutoff_utc_s"] = cutoff
            query_raw = json.dumps(query,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
        with tempfile.TemporaryDirectory(prefix="alphalab-source-read-cli-") as directory:
            work = Path(directory)
            state = work / "preserved-state"
            state.write_bytes(b"Synthetic state sentinel must not be opened as a database")
            before = snapshot(work)
            process = subprocess.run([str(self.binary),"--state",str(state),"research-source-admission",
                "--roster",str(ROOT / "examples/research/universe/roster.synthetic.json"),
                "--snapshot",str(ROOT / "examples/research/asof/snapshot.synthetic.json"),
                "--use-at-utc-s",str(use_at)],input=query_raw,capture_output=True,timeout=15,cwd=work,
                env={"PATH":str(work / "no-python")})
            self.assertEqual(process.returncode,0,process.stderr.decode(errors="replace"))
            self.assertEqual(snapshot(work),before)
        return json.loads(process.stdout),query_raw

    async def test_source_admission_builtin_scenarios_are_byte_bound_without_state(self):
        paths = [ROOT / path for path in ("examples/research/universe/query.synthetic.json",
            "examples/research/universe/roster.synthetic.json","examples/research/asof/snapshot.synthetic.json",
            "examples/research/source-admission/rights.synthetic.json",
            "examples/research/source-admission/historical-membership.synthetic.json")]
        original_bytes = {path:path.read_bytes() for path in paths}
        async with self.client(without_python=True) as session:
            for use_at,cutoff,status in ((300,300,"ready"),(500,300,"blocked"),(400,400,"blocked")):
                with self.subTest(use_at=use_at,cutoff=cutoff):
                    request = {"mode":"synthetic_source_admission","use_at_utc_s":use_at,"cutoff_utc_s":cutoff}
                    result = self.unwrap(await session.call_tool("check_data_admission",{"input":request}))
                    expected,query_raw = self.direct_source_admission(use_at,cutoff)
                    self.assertEqual(result,expected)
                    self.assertEqual(result["status"],status)
                    self.assertEqual(result["inputs"],{"query_sha256":hashlib.sha256(query_raw).hexdigest(),
                        "roster_sha256":hashlib.sha256(original_bytes[paths[1]]).hexdigest(),
                        "snapshot_sha256":hashlib.sha256(original_bytes[paths[2]]).hexdigest()})
                    self.assertEqual(result["evidence"],{"rights_sha256":hashlib.sha256(original_bytes[paths[3]]).hexdigest(),
                        "historical_membership_sha256":hashlib.sha256(original_bytes[paths[4]]).hexdigest()})
                    gates = {gate["id"]:gate for gate in result["gates"]}
                    self.assertEqual(set(gates),{"source_rights","roster_rights","historical_membership","pit_inputs"})
                    self.assertIs(result["synthetic_only"],True)
                    for field in ("real_data_admitted","research_validated","deployment_permitted"):
                        self.assertIs(result[field],False)
                    if status == "ready":
                        self.assertTrue(all(gate["status"] == "pass" and gate["reason"] is None for gate in gates.values()))
                        self.assertEqual(result["counts"],{"expected_members":2,"provided_members":2,
                                                        "required_observations":2,"selected_observations":2})
                        self.assertRegex(result["panel_sha256"],r"^[a-f0-9]{64}$")
                    else:
                        self.assertIsNone(result["panel_sha256"])
                        self.assertEqual(gates["source_rights" if use_at == 500 else "historical_membership"]["status"],"blocked")
            self.assertEqual(self.unwrap(await session.call_tool("check_data_admission",{}))["scope"],"synthetic_contract_check")
        self.assertEqual({path:path.read_bytes() for path in paths},original_bytes)

    async def test_source_admission_rejects_unsafe_fields_and_forged_receipts(self):
        request = {"mode":"synthetic_source_admission","use_at_utc_s":300,"cutoff_utc_s":300}
        async with self.client(without_python=True) as session:
            for supplied in ({**request,"path":"/etc/passwd"},{**request,"url":"https://example.invalid"},
                             {**request,"snapshot_json":"{}"},{**request,"policy":"trusted"},
                             {**request,"use_at_utc_s":True},{**request,"cutoff_utc_s":300.0},
                             {**request,"use_at_utc_s":299},{**request,"cutoff_utc_s":-1},
                             {**request,"use_at_utc_s":253402300800},
                             {key:value for key,value in request.items() if key != "cutoff_utc_s"}):
                error = await self.rejected(session,"check_data_admission",{"input":supplied})
                self.assertIsNone(error.structuredContent)
        original,_ = self.direct_source_admission(300,300)
        variants = []
        for name in ("input_hash","evidence_hash","gate","status","counts","authorization","extra"):
            altered = copy.deepcopy(original)
            if name == "input_hash": altered["inputs"]["query_sha256"] = "0"*64
            elif name == "evidence_hash": altered["evidence"]["rights_sha256"] = "0"*64
            elif name == "gate": altered["gates"][1] = copy.deepcopy(altered["gates"][0])
            elif name == "status": altered["status"] = "blocked"
            elif name == "counts": altered["counts"]["selected_observations"] = 1
            elif name == "authorization": altered["real_data_admitted"] = True
            else: altered["private"] = TOKEN
            variants.append(altered)
        with tempfile.TemporaryDirectory(prefix="alphalab-source-response-negative-") as directory:
            work = Path(directory)
            response = work / "response.json"
            executable = work / "response-fixture"
            executable.write_text("#!"+sys.executable+"\nfrom pathlib import Path\nimport sys\n"
                                  "sys.stdout.buffer.write(Path("+repr(str(response))+").read_bytes())\n")
            executable.chmod(0o700)
            async with self.client(binary=executable,without_python=True) as session:
                for altered in variants:
                    response.write_text(json.dumps(altered))
                    error = await self.rejected(session,"check_data_admission",{"input":request})
                    self.assertNotIn(TOKEN,str(error))
                response.write_text(json.dumps(original))
                self.assertEqual(self.unwrap(await session.call_tool("check_data_admission",{"input":request})),original)

    @unittest.skipUnless(os.environ.get("ALPHALAB_PRIOR_SOURCE_ADMISSION_BINARY"),"optional actual pre-command Rust executable")
    async def test_source_admission_old_binary_is_explicitly_unavailable(self):
        prior = Path(os.environ["ALPHALAB_PRIOR_SOURCE_ADMISSION_BINARY"]).resolve()
        async with self.client(binary=prior,without_python=True) as session:
            response = await self.rejected(session,"check_data_admission",{"input":{
                "mode":"synthetic_source_admission","use_at_utc_s":300,"cutoff_utc_s":300}})
            self.assertIn("unavailable in the configured Rust executable",response.content[0].text)
            self.assertEqual(self.unwrap(await session.call_tool("check_data_admission",{}))["scope"],"synthetic_contract_check")

    async def test_datasets_come_from_actual_executable_and_preserve_derived_provenance(self):
        async with self.client(without_python=True) as session:
            value = self.unwrap(await session.call_tool("list_datasets",{}))
            self.assertEqual(value,self.direct_cli("research-datasets"))
            self.assertEqual(value["scope"],"registered_synthetic_dataset_metadata")
            self.assertIs(value["real_data_catalog"],False)
            self.assertIs(value["synthetic_only"],True)
            self.assertIs(value["research_validated"],False)
            self.assertIs(value["deployment_permitted"],False)
            datasets = {dataset["fixture"]:dataset for dataset in value["datasets"]}
            self.assertEqual(set(datasets),{"pit_ic_v1","pit_ic_late_v1","portfolio_v1","weighted_difference_v1",
                                           "portfolio_study_baseline_v1","portfolio_study_candidate_v1",
                                           "factor_grid_11_v1","factor_grid_22_v1","factor_grid_12_v1"})
            for dataset in datasets.values():
                self.assertEqual(dataset["real_data_rights"],"not_assessed")
                self.assertIsNone(dataset["real_data_coverage"])
                for document in dataset["documents"]:
                    self.assertFalse(Path(document["source"]).is_absolute())
                    raw = (ROOT / document["source"]).read_bytes()
                    self.assertEqual(document["source_sha256"],hashlib.sha256(raw).hexdigest())
                    self.assertEqual(document["source_bytes"],len(raw))
            ordinary = {doc["slot"]:doc for doc in datasets["pit_ic_v1"]["documents"]}
            late = {doc["slot"]:doc for doc in datasets["pit_ic_late_v1"]["documents"]}
            self.assertIsNone(datasets["pit_ic_v1"]["derivation"])
            self.assertEqual(datasets["pit_ic_late_v1"]["derivation"]["received_at_utc_s"],301)
            for slot in ordinary:
                self.assertEqual(ordinary[slot]["source_sha256"],late[slot]["source_sha256"])
                if slot in ("scores","query"):
                    self.assertEqual(late[slot]["materialization"],"derived_in_memory")
                    self.assertNotEqual(late[slot]["fixture_document_sha256"],ordinary[slot]["fixture_document_sha256"])
                else:
                    self.assertEqual(late[slot]["fixture_document_sha256"],ordinary[slot]["fixture_document_sha256"])
            scores = (ROOT / ordinary["scores"]["source"]).read_bytes()
            derived_scores = scores.replace(b'"received_at_utc_s": 210',b'"received_at_utc_s": 301',1)
            derived_sha = hashlib.sha256(derived_scores).hexdigest()
            self.assertEqual(late["scores"]["fixture_document_sha256"],derived_sha)
            query = (ROOT / ordinary["query"]["source"]).read_bytes()
            derived_query = query.replace(hashlib.sha256(scores).hexdigest().encode(),derived_sha.encode(),1)
            self.assertEqual(late["query"]["fixture_document_sha256"],hashlib.sha256(derived_query).hexdigest())
            weighted = datasets["weighted_difference_v1"]
            self.assertEqual([doc["slot"] for doc in weighted["documents"]],
                             ["query","roster","scores","prices","raw_signals","base_query","formula","lineage"])
            self.assertEqual(weighted["derivation"]["parameters"],{"left_weight":1,"right_weight":1})
            self.assertEqual(weighted["derivation"]["generation_policy"],"recompute_after_approval_require_exact_frozen_outputs")
            for doc in weighted["documents"]:
                expected = "embedded_generated_reference" if doc["slot"] in ("query","scores","formula","lineage") else "embedded_original"
                self.assertEqual(doc["materialization"],expected)
                self.assertEqual(doc["source_sha256"],doc["fixture_document_sha256"])
                self.assertEqual(doc["source_bytes"],doc["fixture_document_bytes"])
            for arm in ("baseline","candidate"):
                study = datasets["portfolio_study_"+arm+"_v1"]
                self.assertEqual([doc["slot"] for doc in study["documents"]],
                                 ["query","roster1","roster2","roster3","scores","quotes","plan","observations"])
                self.assertEqual(study["derivation"]["arm"],arm)
                self.assertEqual(study["derivation"]["budget_units_per_attempt"],1)
                self.assertEqual(study["derivation"]["study_budget"]["max_replay_invocations"],2)
                for doc in study["documents"]:
                    expected = "embedded_original" if doc["slot"] in ("plan","observations") else "embedded_generated_reference"
                    self.assertEqual(doc["materialization"],expected)
                    self.assertEqual(doc["source_sha256"],doc["fixture_document_sha256"])
            for fixture,member,parameters in (("factor_grid_11_v1","w11",{"left_weight":1,"right_weight":1}),
                                              ("factor_grid_22_v1","w22",{"left_weight":2,"right_weight":2}),
                                              ("factor_grid_12_v1","w12",{"left_weight":1,"right_weight":2})):
                entry = datasets[fixture]
                self.assertEqual(entry["derivation"]["grid_member"],member)
                self.assertEqual(entry["derivation"]["parameters"],parameters)
                self.assertEqual(entry["derivation"]["kind"],"fixed_grid_weighted_difference")
                for doc in entry["documents"]:
                    self.assertEqual(doc["materialization"],"embedded_generated_reference" if doc["slot"] in ("query","scores","formula","lineage") else "embedded_original")
                    self.assertEqual(doc["source_sha256"],doc["fixture_document_sha256"])
            for args in ({"path":"/etc/passwd"},{"fixture":"pit_ic_v1"},{"input":{}},{"limit":1}):
                await self.rejected(session,"list_datasets",args)
            self.assertEqual(self.unwrap(await session.call_tool("list_datasets",{})),value)

    async def test_selected_historical_attempt_never_becomes_latest_success_or_foreign_data(self):
        self.fixture.start(without_python=True)
        failed = self.fixture.completed("pit_ic_v1","retry-read","Keep original failure",budget=2,expected="failed")
        late = self.fixture.completed("pit_ic_late_v1","late-read","Retain blocked evidence",expected="blocked")
        self.h.stop()
        self.fixture.start()
        code, _ = self.h.call("POST",history.helper.BASE+"/"+failed["run_id"]+"/approve",
                              {"definition_sha256":failed["definition_sha256"],"expected_attempt":1},owner=history.OWNER)
        self.assertEqual(code,200)
        successful = self.h.terminal(failed["run_id"],"succeeded",owner=history.OWNER,spent=2,attempts=2)
        portfolio = self.fixture.completed("portfolio_v1","portfolio-read","Read archived portfolio")
        foreign = self.fixture.completed("pit_ic_late_v1","foreign-read","PRIVATE_FOREIGN",owner=history.OTHER,expected="blocked")
        pending = self.h.submit({"idempotency_key":"pending-read","question":"Not yet executed","fixture":"pit_ic_v1","budget_units":1},owner=history.OWNER)
        original = [self.h.get(run["run_id"],owner=history.OWNER) for run in (successful,late,portfolio,pending)]
        self.h.stop()
        self.fixture.start(without_python=True)
        before = self.fixture.ledger()
        origin = f"http://{self.h.host}:{self.h.port}"
        async with self.client(origin=origin,token=self.h.agent_token,without_python=True) as session:
            for run, attempt, expected in ((successful,1,"failed"),(successful,2,"succeeded"),(late,1,"blocked"),(portfolio,1,"succeeded")):
                with self.subTest(fixture=run["definition"]["fixture"],attempt=attempt,status=expected):
                    value = self.unwrap(await session.call_tool("get_backtest_results",{"run_id":run["run_id"],"attempt":attempt}))
                    selected = run["attempts"][attempt-1]
                    self.assertEqual(value["scope"],"synthetic_stored_backtest_result")
                    self.assertEqual(value["run_id"],run["run_id"])
                    self.assertEqual(value["attempt"],attempt)
                    self.assertEqual(value["attempt_status"],expected)
                    self.assertEqual(value["definition_sha256"],run["definition_sha256"])
                    self.assertEqual(value["manifest"],selected["manifest"])
                    self.assertEqual(value["manifest_sha256"],selected["manifest_sha256"])
                    self.assertEqual(value["result_sha256"],selected["manifest"]["result_sha256"])
                    self.assertIs(value["recomputed"],False)
                    self.assertIs(value["research_validated"],False)
                    self.assertIs(value["deployment_permitted"],False)
                    self.assertEqual(value["attempt_costs"],{"work_units":1,"paid_api_cost_usd":0})
                    if expected == "failed":
                        self.assertIsNone(value["result"])
                        self.assertEqual(value["error"],"worker_failed")
                    elif expected == "blocked":
                        self.assertEqual(value["result"]["block"]["reason"],"incomplete_panel")
                    elif run["definition"]["fixture"] == "portfolio_v1":
                        self.assertEqual(value["result"]["result"]["ending_cash_minor"],2070)
                        self.assertAlmostEqual(value["result"]["result"]["net_return"],0.035,places=12)
                    else:
                        self.assertAlmostEqual(value["result"]["calculation"]["periods"][0]["pearson_ic"],math.sqrt(12/13),places=12)
                    self.assertEqual(self.unwrap(await session.call_tool("get_backtest_results",{"run_id":run["run_id"],"attempt":attempt})),value)
            for args in ({"run_id":foreign["run_id"],"attempt":1},{"run_id":pending["run_id"],"attempt":1},
                         {"run_id":successful["run_id"],"attempt":3},{"run_id":"0"*32,"attempt":1},
                         {"run_id":successful["run_id"]},{"run_id":successful["run_id"],"attempt":True},
                         {"run_id":successful["run_id"],"attempt":"1"},
                         {"run_id":successful["run_id"],"attempt":1,"owner":history.OTHER}):
                error = await self.rejected(session,"get_backtest_results",args)
                self.assertNotIn("PRIVATE_FOREIGN",str(error))
        self.assertEqual(self.fixture.ledger(),before)
        self.assertEqual([self.h.get(run["run_id"],owner=history.OWNER) for run in (successful,late,portfolio,pending)],original)

    async def test_study_originals_instance_and_arm_bindings_fail_closed(self):
        self.fixture.start()
        run = self.fixture.completed("portfolio_study_baseline_v1","read-schema.baseline","Frozen study read boundaries")
        self.h.stop()
        changed = []
        for change in ("missing_original", "wrong_arm_source", "instance", "result_arm", "plan", "transformation"):
            value = copy.deepcopy(run)
            documents = value["definition"]["inputs"]["documents"]
            if change == "missing_original":
                documents.pop()
            elif change == "wrong_arm_source":
                documents[0]["source"] = "examples/research/portfolio-study/query.candidate.generated.json"
            elif change == "instance":
                value["definition"]["execution_admission"].pop("study_instance_sha256")
            elif change == "result_arm":
                value["result"]["bindings"]["score_field"] = "baseline_plus_fixed_overlay"
                value["attempts"][0]["result"] = copy.deepcopy(value["result"])
            elif change == "plan":
                plan = json.loads(documents[6]["content"])
                plan["observations_sha256"] = "0" * 64
                raw = json.dumps(plan,separators=(",",":"),sort_keys=True).encode()
                documents[6].update(content=raw.decode(),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),
                                    embedded_source_sha256=hashlib.sha256(raw).hexdigest())
                value["definition"]["inputs"]["sha256"] = hashlib.sha256(
                    json.dumps(documents,separators=(",",":"),sort_keys=True).encode()).hexdigest()
            else:
                value["definition"]["recipe"]["manifest"]["transformation"]["arm"] = "candidate"
            changed.append(value)
        responses = iter([(200,value) for value in changed] + [(200,run)])
        with transport.endpoint(lambda *_:next(responses)) as (origin,calls):
            async with self.client(origin=origin,token=TOKEN) as session:
                for _ in changed:
                    error = await self.rejected(session,"get_backtest_results",{"run_id":run["run_id"],"attempt":1})
                    self.assertNotIn(TOKEN,str(error))
                value = self.unwrap(await session.call_tool("get_backtest_results",{"run_id":run["run_id"],"attempt":1}))
                self.assertEqual(value["definition"]["plan"]["budget"]["max_retries"],0)
                self.assertEqual(value["result"]["bindings"],run["result"]["bindings"])
            self.assertEqual(len(calls),len(changed)+1)

    async def test_weighted_formula_sources_and_result_bindings_fail_closed(self):
        self.fixture.start()
        run = self.fixture.completed("weighted_difference_v1","weighted-schema","Fixed formula schema boundary")
        self.h.stop()
        changed = []
        for change in ("source", "slot", "bytes", "digest", "formula", "binding", "binding_type", "transformation"):
            value = copy.deepcopy(run)
            documents = value["definition"]["inputs"]["documents"]
            if change == "source":
                documents[6]["source"] = "/private/" + TOKEN
            elif change == "slot":
                documents[6]["slot"] = "scores"
            elif change == "bytes":
                documents[6]["bytes"] += 1
            elif change == "digest":
                documents[6]["sha256"] = "0" * 64
            elif change == "formula":
                formula = json.loads(documents[6]["content"])
                formula["parameters"]["left_weight"] = 2
                raw = json.dumps(formula,separators=(",",":"),sort_keys=True).encode()
                documents[6].update(content=raw.decode(),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),
                                    embedded_source_sha256=hashlib.sha256(raw).hexdigest())
                value["definition"]["inputs"]["sha256"] = hashlib.sha256(
                    json.dumps(documents,separators=(",",":"),sort_keys=True).encode()).hexdigest()
            elif change in ("binding", "binding_type"):
                if change == "binding_type":
                    value["result"]["bindings"]["schema_version"] = True
                else:
                    value["result"]["bindings"]["score_source_id"] = "SYNTHETIC_FACTOR_RECIPE_SCORE_" + "0" * 64
                value["attempts"][0]["result"] = copy.deepcopy(value["result"])
            else:
                value["definition"]["recipe"]["manifest"]["transformation"]["generated_slots"] = ["query"] * 4
            changed.append(value)
        responses = iter([(200,value) for value in changed] + [(200,run)])
        with transport.endpoint(lambda *_:next(responses)) as (origin,calls):
            async with self.client(origin=origin,token=TOKEN) as session:
                for _ in changed:
                    error = await self.rejected(session,"get_backtest_results",{"run_id":run["run_id"],"attempt":1})
                    self.assertNotIn(TOKEN,str(error))
                value = self.unwrap(await session.call_tool("get_backtest_results",{"run_id":run["run_id"],"attempt":1}))
                self.assertEqual(value["definition"]["formula"]["parameters"],{"left_weight":1,"right_weight":1})
                self.assertEqual(value["result"]["bindings"],run["result"]["bindings"])
            self.assertEqual(len(calls),len(changed)+1)

    async def test_unbound_or_secret_bearing_upstream_cannot_escape_the_projection(self):
        self.fixture.start()
        run = self.fixture.completed("pit_ic_v1","transport-binding","Known fixture result")
        self.h.stop()
        bad_hash = copy.deepcopy(run)
        bad_hash["manifest_sha256"] = bad_hash["attempts"][0]["manifest_sha256"] = "0"*64
        bad_id = copy.deepcopy(run)
        bad_id["run_id"] = "0"*32
        leaked = {**run,"private":TOKEN}
        bad_result = copy.deepcopy(run)
        bad_result["attempts"][0]["result"]["research_validated"] = True
        bad_result["result"] = bad_result["attempts"][0]["result"]
        responses = iter([(200,bad_hash),(200,bad_id),(200,leaked),(200,bad_result),(404,{"secret":TOKEN}),(200,run)])
        with transport.endpoint(lambda *_:next(responses)) as (origin,calls):
            async with self.client(origin=origin,token=TOKEN) as session:
                for _ in range(5):
                    error = await self.rejected(session,"get_backtest_results",{"run_id":run["run_id"],"attempt":1})
                    self.assertNotIn(TOKEN,str(error))
                value = self.unwrap(await session.call_tool("get_backtest_results",{"run_id":run["run_id"],"attempt":1}))
                self.assertEqual(value["manifest_sha256"],run["manifest_sha256"])
            self.assertEqual(len(calls),6)
            for method,path,headers,body in calls:
                self.assertEqual(method,"GET")
                self.assertEqual(path,history.helper.BASE+"/"+run["run_id"])
                self.assertIsNone(body)
                self.assertTrue(headers["authorization"] == "Bearer "+TOKEN)
                self.assertNotIn("x-alpha-user-id",headers)
                self.assertNotIn("origin",headers)

    async def test_resource_usage_preserves_manifest_presence_and_rejects_forgery(self):
        self.fixture.start()
        run = self.fixture.completed("pit_ic_v1", "resource-projection", "Synthetic usage fixture")
        real_usage = run["manifest"]["resource_usage"]
        self.assertEqual(real_usage["method"], "linux_rusage_thread_wait4")
        self.assertGreater(real_usage["wall_ns"], 0)
        self.assertEqual([child["state"] for child in real_usage["subprocesses"]], ["exited"])
        async with self.client(origin=f"http://{self.h.host}:{self.h.port}", token=self.h.agent_token) as session:
            params = {"run_id": run["run_id"]}
            current = self.unwrap(await session.call_tool("get_run_status", params))
            archived = self.unwrap(await session.call_tool("get_backtest_results", {**params, "attempt": 1}))
            self.assertEqual(current["manifest"], run["manifest"])
            self.assertEqual(archived["manifest"], current["manifest"])
            self.assertEqual(archived["resource_usage"], real_usage)
        self.h.stop()

        def rehash(value):
            manifest = value["manifest"]
            raw = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
            sha = hashlib.sha256(raw).hexdigest()
            value["attempts"][0]["manifest"] = copy.deepcopy(manifest)
            value["manifest_sha256"] = value["attempts"][0]["manifest_sha256"] = sha

        legacy = copy.deepcopy(run)
        legacy["manifest"].pop("resource_usage", None)
        rehash(legacy)
        measured = copy.deepcopy(run)
        usage = {"schema_version": 1, "method": "linux_rusage_thread_wait4", "wall_ns": 1000,
                 "thread": {"user_cpu_us": 2, "system_cpu_us": 3, "reason": None},
                 "subprocesses": [{"sequence": 1, "worker_sha256": "a" * 64, "state": "exited",
                                   "exit_code": 0, "wall_ns": 500, "user_cpu_us": 4, "system_cpu_us": 6,
                                   "reason": None}],
                 "total_cpu_us": 15, "total_cpu_reason": None}
        measured["manifest"]["resource_usage"] = usage
        rehash(measured)
        launch_failed = {**usage["subprocesses"][0], "state": "launch_failed",
                         "exit_code": None, "wall_ns": None, "user_cpu_us": None, "system_cpu_us": None,
                         "reason": "process_launch_failed"}
        unstarted = {**launch_failed, "state": "not_started", "reason": "host_path_unavailable"}
        partial_usages = (
            {**usage, "subprocesses": [launch_failed], "total_cpu_us": None,
             "total_cpu_reason": "subprocess_cpu_unavailable"},
            {**usage, "subprocesses": [unstarted], "total_cpu_us": 5},
            {**usage, "subprocesses": [launch_failed], "total_cpu_us": None,
             "thread": {"user_cpu_us": None, "system_cpu_us": None, "reason": "thread_cpu_sample_failed"},
             "total_cpu_reason": "thread_cpu_unavailable"},
        )
        partial_receipts = []
        for partial_usage in partial_usages:
            partial = copy.deepcopy(measured)
            partial["manifest"]["resource_usage"] = partial_usage
            rehash(partial)
            partial_receipts.append(partial)
        invalid = []
        for replacement in (None, {**usage, "schema_version": True}, {**usage, "wall_ns": True},
                            {**usage, "total_cpu_us": 9},
                            {**usage, "extra": TOKEN},
                            {**usage, "subprocesses": [{**usage["subprocesses"][0], "sequence": 2}]},
                            {**usage, "subprocesses": [{**usage["subprocesses"][0], "state": "wait_failed"}]},
                            {**usage, "subprocesses": [launch_failed], "total_cpu_us": 5}):
            forged = copy.deepcopy(measured)
            forged["manifest"]["resource_usage"] = replacement
            rehash(forged)
            invalid.append(forged)
        stale_hash = copy.deepcopy(measured)
        stale_hash["manifest"]["resource_usage"]["wall_ns"] += 1
        stale_hash["attempts"][0]["manifest"] = copy.deepcopy(stale_hash["manifest"])
        invalid.append(stale_hash)

        for tool, params in (
            ("get_run_status", {"run_id": run["run_id"]}),
            ("get_backtest_results", {"run_id": run["run_id"], "attempt": 1}),
        ):
            responses = iter([legacy, measured, *partial_receipts, *invalid])
            with transport.endpoint(lambda *_: (200, next(responses))) as (origin, _):
                async with self.client(origin=origin, token=TOKEN) as session:
                    historical = self.unwrap(await session.call_tool(tool, params))
                    latest = self.unwrap(await session.call_tool(tool, params))
                    self.assertNotIn("resource_usage", historical)
                    self.assertNotIn("resource_usage", historical["manifest"])
                    self.assertEqual(latest["manifest"]["resource_usage"], usage)
                    self.assertEqual(historical["manifest_sha256"], legacy["manifest_sha256"])
                    self.assertEqual(latest["manifest_sha256"], measured["manifest_sha256"])
                    if tool == "get_backtest_results":
                        self.assertEqual(latest["resource_usage"], usage)
                        self.assertEqual(latest["attempt_costs"], {"work_units": 1, "paid_api_cost_usd": 0})
                    else:
                        self.assertNotIn("resource_usage", historical["attempts"][0]["manifest"])
                        self.assertEqual(latest["attempts"][0]["manifest"]["resource_usage"], usage)
                    for partial_usage in partial_usages:
                        partial = self.unwrap(await session.call_tool(tool, params))
                        self.assertEqual(partial["manifest"]["resource_usage"], partial_usage)
                    for _ in invalid:
                        error = await self.rejected(session, tool, params)
                        self.assertNotIn(TOKEN, error.model_dump_json())


if __name__ == "__main__":
    unittest.main(verbosity=2)
