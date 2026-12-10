"""Official SDK boundary checks for the opt-in, read-only fixed-grid projection."""

from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import timedelta
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "integrations/research_mcp/server.py"
TOKEN = "c" * 64
BASE = {"research_pit_ic", "research_portfolio_replay"}
RUNS = {"submit_research", "get_run_status"}


def helper(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


history = helper("_grid_history", ROOT / "tests/research_history_http.py")
transport = helper("_grid_mock", ROOT / "tests/test_research_run_tools.py")


class ResearchGridMcpTests(unittest.IsolatedAsyncioTestCase):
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
    async def client(self, origin=None, token=None, flag="1", history_enabled=False):
        environment = {"PATH":os.defpath}
        if origin is not None:
            environment["SYNTHETIC_RUN_URL"] = origin
        if token is not None:
            environment["SYNTHETIC_RUN_TOKEN"] = token
        if flag is not None:
            environment["ALPHALAB_RESEARCH_GRID_TOOLS"] = flag
        if history_enabled:
            environment["ALPHALAB_RESEARCH_HISTORY_TOOLS"] = "1"
        params = StdioServerParameters(command=sys.executable,
            args=["-I","-B",str(SERVER),"--binary",str(self.binary)],env=environment)
        with tempfile.TemporaryFile(mode="w+",encoding="utf-8") as log:
            async with stdio_client(params,errlog=log) as (reader,writer):
                async with ClientSession(reader,writer,read_timeout_seconds=timedelta(seconds=20)) as session:
                    await session.initialize()
                    yield session

    def unwrap(self, response):
        self.assertFalse(response.isError,response.content)
        self.assertEqual([json.loads(item.text) for item in response.content if item.type == "text"],
                         [response.structuredContent])
        return response.structuredContent

    async def test_exact_flag_grant_and_read_only_inventory(self):
        with transport.endpoint(lambda *_:(404,{})) as (origin,calls):
            for flag,address,token,history_enabled,expected in (
                (None,None,None,False,BASE),("1",None,None,False,BASE),
                ("true",origin,TOKEN,False,BASE|RUNS),("0",origin,TOKEN,False,BASE|RUNS),
                (None,origin,TOKEN,True,BASE|RUNS|{"search_research","compare_factors","search_factor_history"}),
                ("1",origin,TOKEN,False,BASE|RUNS|{"get_factor_grid"}),
            ):
                async with self.client(address,token,flag,history_enabled) as session:
                    tools = {item.name:item for item in (await session.list_tools()).tools}
                    self.assertEqual(set(tools),expected)
                    if "get_factor_grid" in tools:
                        tool = tools["get_factor_grid"]
                        self.assertTrue(tool.annotations.readOnlyHint)
                        self.assertTrue(tool.annotations.idempotentHint)
                        self.assertFalse(tool.annotations.destructiveHint)
                        self.assertFalse(tool.annotations.openWorldHint)
                        self.assertFalse(tool.inputSchema["additionalProperties"])
                        for invalid in ({},{"study_key":None},{"study_key":1},{"study_key":"x","owner":"other"},
                                        {"study_key":"../x"},{"study_key":"x"*111},{"study_key":"x\u0000"}):
                            result = await session.call_tool("get_factor_grid",invalid)
                            self.assertTrue(result.isError)
                            self.assertIsNone(result.structuredContent)
            self.assertEqual(calls,[])

    async def test_actual_partial_grid_and_corrupt_response_binding_without_workers(self):
        self.fixture.start(without_python=True)
        key = "grid-mcp-boundary"
        run = self.h.submit({"idempotency_key":key+".w22","question":"Read frozen sensitivity evidence",
                             "fixture":"factor_grid_22_v1","budget_units":1},owner=history.OWNER)
        self.assertEqual(run["status"],"awaiting_approval")
        code,original = self.h.call("POST",history.helper.BASE+"/factor-grid",{"study_key":key},owner=history.OWNER)
        self.assertEqual(code,200)
        before = self.fixture.ledger()
        async with self.client(f"http://{self.h.host}:{self.h.port}",self.h.agent_token) as session:
            value = self.unwrap(await session.call_tool("get_factor_grid",{"study_key":key}))
            self.assertEqual(value,original)
            self.assertEqual(value["status"],"incomplete")
            self.assertEqual(value["usage"]["recipe_attempts"],0)
            self.assertEqual([row["status"] for row in value["attempts"]],["not_submitted","awaiting_approval","not_submitted"])
            self.assertEqual(value["plan_sha256"],hashlib.sha256(json.dumps(value["plan"],sort_keys=True,separators=(",",":")).encode()).hexdigest())
            self.assertEqual(self.unwrap(await session.call_tool("get_factor_grid",{"study_key":key})),value)
            missing = await session.call_tool("get_factor_grid",{"study_key":"other-study"})
            self.assertTrue(missing.isError)
        self.assertEqual(self.fixture.ledger(),before)
        corrupted = []
        for kind in ("request","parameters","factor","plan","budget","missing","completion","metric","selection","signature"):
            bad = deepcopy(original)
            if kind == "request": bad["study_key"] = "other-study"
            elif kind == "parameters": bad["attempts"][1]["parameters"]["left_weight"] = 1
            elif kind == "factor": bad["attempts"][1]["factor_sha256"] = "0"*64
            elif kind == "plan": bad["plan_sha256"] = "0"*64
            elif kind == "budget": bad["usage"]["spent_units"] = 1
            elif kind == "missing": bad["attempts"].pop()
            elif kind == "completion": bad["status"] = "computed"
            elif kind == "metric": bad["attempts"][1]["metrics"]["pearson_ic"] = {"value":1.0,"reason":None}
            elif kind == "selection": bad["candidate_selection"] = "attempt-2"
            else: bad["review_signature_created"] = True
            corrupted.append(bad)
        replies = iter([(200,bad) for bad in corrupted] + [(200,original)])
        with transport.endpoint(lambda *_:next(replies)) as (origin,calls):
            async with self.client(origin,TOKEN) as session:
                for _ in corrupted:
                    result = await session.call_tool("get_factor_grid",{"study_key":key})
                    self.assertTrue(result.isError)
                    self.assertIsNone(result.structuredContent)
                    self.assertNotIn(TOKEN,str(result))
                self.assertEqual(self.unwrap(await session.call_tool("get_factor_grid",{"study_key":key})),original)
            for method,path,headers,body in calls:
                self.assertEqual((method,path,body),("POST",history.helper.BASE+"/factor-grid",{"study_key":key}))
                self.assertNotIn("x-alpha-user-id",headers)
                self.assertNotIn("origin",headers)
        self.assertEqual(self.fixture.ledger(),before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
