"""Offline comparison of RD-Agent's pinned Qlib IC kernel and AlphaLab's Rust route."""

from __future__ import annotations

import argparse
from abc import abstractmethod
import ast
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from typing import Tuple


ROOT = Path(__file__).resolve().parents[2]
RDAGENT_COMMIT = "484776c211e4fbbeef03e0ec00d6bbee7362a4f4"
BASELINE_QLIB_COMMIT = "2fb9380b342556ddb50a4b24e4fe8655d548b2b8"
CURRENT_QLIB_COMMIT = "8a165037314818e6d6b93dc165841e5582063a74"
DOCKERFILE = "third_party/rdagent/qlib.Dockerfile"
RDAGENT_EVALUATOR = "third_party/rdagent/eva_utils.py"
ALPHA = "third_party/qlib/qlib/contrib/eva/alpha.py"
LICENSE = "third_party/qlib/LICENSE"
EXTRACTION = "workers/qlib_ic/calc_ic.py"
ADAPTER = "workers/qlib_ic/adapter.py"
RUNTIME = {"python": "3.12.14", "numpy": "2.3.5", "pandas": "2.2.3", "scipy": "1.17.0"}
MAX_INPUT = 65_536
MAX_SOURCE = 65_536
MAX_OUTPUT = 256 * 1024
MAX_DIAGNOSTIC = 4096
TIMEOUT_SECONDS = 30
ABSOLUTE_TOLERANCE = 1e-12
ENGINE = "qlib.calc_ic"
FACTOR_EVALUATOR = "rdagent.components.coder.factor_coder.eva_utils.FactorIndexEvaluator"
COVERAGE_CLASSES = ("FactorEvaluator", "FactorIndexEvaluator")
# Fixture contract is declared independently of the candidate stdin bytes.
EXPECTED_KEYS = tuple(
    (decision, instrument)
    for decision in (1704153600, 1704240000)
    for instrument in ("SYN_A", "SYN_B", "SYN_C")
)


class ComparisonError(Exception):
    """Static failure code for the local comparison."""


@dataclass(frozen=True)
class UpstreamFile:
    repository: str
    commit: str
    source_path: str
    retained_path: str
    git_blob_sha1: str
    sha256: str

    def verify(self, root: Path, embedded: dict[str, bytes] | None = None) -> bytes:
        raw = source_bytes(root, self.retained_path, embedded)
        blob = b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw
        if hashlib.sha1(blob).hexdigest() != self.git_blob_sha1 or digest(raw) != self.sha256:
            raise ComparisonError(f"upstream_source_mismatch: {self.retained_path}")
        return raw

    def evidence(self) -> dict:
        return {
            "repository": self.repository,
            "commit": self.commit,
            "upstream_url": f"https://github.com/{self.repository}/blob/{self.commit}/{self.source_path}",
            "retained_path": self.retained_path,
            "git_blob_sha1": self.git_blob_sha1,
            "sha256": self.sha256,
        }


LICENSE_BLOB = "9e841e7a26e4eb057b24511e7b92d42b257a80e5"
LICENSE_SHA256 = "c2cfccb812fe482101a8f04597dfc5a9991a6b2748266c47ac91b6a5aae15383"
ALPHA_BLOB = "2c2f9ea7e182dcd89ecd3c99a3b9635131397a59"
ALPHA_SHA256 = "f8e6eb2a4647cb7b2f6ce316fec36f875dcf9125d21515790a145435f5d26229"
UPSTREAM_FILES = (
    UpstreamFile("microsoft/RD-Agent", RDAGENT_COMMIT, "rdagent/scenarios/qlib/docker/Dockerfile",
                 DOCKERFILE, "3b5b206b24fea09a2d64359db0a1de868f4848ad",
                 "bbfc738c531baa86ee85924b5a6c6e403e0efc7fe416b835a96fca2aa5e3f54f"),
    UpstreamFile("microsoft/RD-Agent", RDAGENT_COMMIT, "LICENSE", LICENSE, LICENSE_BLOB, LICENSE_SHA256),
    UpstreamFile("microsoft/RD-Agent", RDAGENT_COMMIT, "rdagent/components/coder/factor_coder/eva_utils.py",
                 RDAGENT_EVALUATOR, "c204f48e581c2bde1a9a054203ba45b93ca4c0e0",
                 "8a8eaa7329c54e1dd89784bca3f94b8d34a96870b54241ab82377791246b5982"),
    UpstreamFile("microsoft/qlib", BASELINE_QLIB_COMMIT, "qlib/contrib/eva/alpha.py",
                 ALPHA, ALPHA_BLOB, ALPHA_SHA256),
    UpstreamFile("microsoft/qlib", BASELINE_QLIB_COMMIT, "LICENSE", LICENSE, LICENSE_BLOB, LICENSE_SHA256),
    UpstreamFile("microsoft/qlib", CURRENT_QLIB_COMMIT, "qlib/contrib/eva/alpha.py",
                 ALPHA, ALPHA_BLOB, ALPHA_SHA256),
    UpstreamFile("microsoft/qlib", CURRENT_QLIB_COMMIT, "LICENSE", LICENSE, LICENSE_BLOB, LICENSE_SHA256),
)
ADAPTER_SHA256 = "05d6dbaf3c6cf984b3c098c347c6ebd7dbac01388bad8532431d4bfaca53f177"


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def bounded_read(path: Path, limit: int) -> bytes:
    try:
        with path.open("rb") as file:
            raw = file.read(limit + 1)
    except OSError:
        raise ComparisonError("source_unavailable") from None
    if len(raw) > limit:
        raise ComparisonError("source_too_large")
    return raw


def source_bytes(root: Path, relative: str, embedded: dict[str, bytes] | None) -> bytes:
    """The CLI reads retained files; the fixed Rust arm supplies compiled literals."""
    if embedded is None:
        return bounded_read(root / relative, MAX_SOURCE)
    raw = embedded.get(relative)
    if type(raw) is not bytes or len(raw) > MAX_SOURCE:
        raise ComparisonError("invalid_embedded_source")
    return raw


@dataclass(frozen=True)
class VerifiedSource:
    extraction: bytes
    adapter: bytes
    license: bytes
    coverage_extraction: bytes

    @property
    def current_worker_sha256(self) -> str:
        return digest(b'"""\n' + self.license + b'"""\n' + self.extraction + b"\n" + self.adapter)

    def evidence(self) -> dict:
        return {
            "rdagent_commit": RDAGENT_COMMIT,
            "rdagent_qlib_pin": BASELINE_QLIB_COMMIT,
            "current_qlib_commit": CURRENT_QLIB_COMMIT,
            "upstream_files": [file.evidence() for file in UPSTREAM_FILES],
            "extraction_sha256": digest(self.extraction),
            "rdagent_coverage_extraction_sha256": digest(self.coverage_extraction),
            "input_adapter_sha256": digest(self.adapter),
            "current_worker_sha256": self.current_worker_sha256,
            "shared_upstream_blob": True,
            "license": "MIT",
        }


def verify_source(root: Path = ROOT, embedded: dict[str, bytes] | None = None) -> VerifiedSource:
    if embedded is not None:
        required = {file.retained_path for file in UPSTREAM_FILES} | {EXTRACTION, ADAPTER}
        if type(embedded) is not dict or set(embedded) != required:
            raise ComparisonError("invalid_embedded_source_bundle")
    dockerfile, rd_license, evaluator, alpha, qlib_license, current_alpha, current_license = (
        file.verify(root, embedded) for file in UPSTREAM_FILES
    )
    pins = re.findall(rb"(?m)^RUN git fetch && git reset ([a-f0-9]{40}) --hard\r?$", dockerfile)
    if pins != [BASELINE_QLIB_COMMIT.encode()] or b"RUN git clone https://github.com/microsoft/qlib.git" not in dockerfile:
        raise ComparisonError("dockerfile_dependency_pin_mismatch")
    if alpha != current_alpha or rd_license != qlib_license or current_license != qlib_license or b"MIT License" not in qlib_license:
        raise ComparisonError("shared_source_or_license_mismatch")

    text = alpha.decode("utf-8")
    function = next((node for node in ast.parse(text).body if isinstance(node, ast.FunctionDef) and node.name == "calc_ic"), None)
    if function is None or function.decorator_list or function.end_lineno is None:
        raise ComparisonError("upstream_function_missing")
    function_text = "".join(text.splitlines(keepends=True)[function.lineno - 1:function.end_lineno])
    extraction = source_bytes(root, EXTRACTION, embedded)
    if extraction != ("import pandas as pd\n\n\n" + function_text).encode("utf-8"):
        raise ComparisonError("upstream_extraction_mismatch")
    adapter = source_bytes(root, ADAPTER, embedded)
    if digest(adapter) != ADAPTER_SHA256:
        raise ComparisonError("input_adapter_source_mismatch")
    evaluator_text = evaluator.decode("utf-8")
    classes = {
        node.name: node for node in ast.parse(evaluator_text).body
        if isinstance(node, ast.ClassDef) and node.name in COVERAGE_CLASSES
    }
    if set(classes) != set(COVERAGE_CLASSES) or any(node.decorator_list for node in classes.values()):
        raise ComparisonError("upstream_coverage_classes_missing")
    lines = evaluator_text.splitlines(keepends=True)
    coverage = "\n\n".join(
        "".join(lines[classes[name].lineno - 1:classes[name].end_lineno]) for name in COVERAGE_CLASSES
    ).encode("utf-8")
    return VerifiedSource(extraction, adapter, qlib_license, coverage)


def check_runtime(actual: dict) -> None:
    if actual != RUNTIME:
        raise ComparisonError("runtime_version_mismatch")


@dataclass(frozen=True)
class InMemoryFactor:
    frame: object

    def execute(self) -> tuple[str, object]:
        return "precomputed synthetic frame", self.frame


def evaluate_factor_coverage(
    expected: tuple[tuple[int, str], ...] | list[tuple[int, str]],
    candidate: tuple[tuple[int, str], ...] | list[tuple[int, str]],
) -> dict:
    """Compare bounded in-memory index keys with RD-Agent and exact wrapper checks."""
    return _evaluate_factor_coverage(expected, candidate, verify_source())


def _evaluate_factor_coverage(expected, candidate, source: VerifiedSource) -> dict:
    for keys in (expected, candidate):
        if not isinstance(keys, (tuple, list)) or len(keys) > 512:
            raise ComparisonError("invalid_factor_coverage_keys")
        for key in keys:
            if (
                not isinstance(key, tuple) or len(key) != 2
                or type(key[0]) is not int or not 0 <= key[0] <= 253_402_300_799
                or not isinstance(key[1], str) or not 1 <= len(key[1]) <= 128
                or not key[1].isprintable() or any(char.isspace() for char in key[1])
            ):
                raise ComparisonError("invalid_factor_coverage_keys")
    if not expected:
        raise ComparisonError("invalid_factor_coverage_keys")
    import pandas as pd
    if pd.__version__ != RUNTIME["pandas"]:
        raise ComparisonError("runtime_version_mismatch")
    namespace = {
        "__name__": "rdagent_pinned_coverage",
        "pd": pd,
        "abstractmethod": abstractmethod,
        "Tuple": Tuple,
        # These two names are annotations only in the extracted classes.
        "Task": object,
        "Workspace": InMemoryFactor,
    }
    exec(compile(source.coverage_extraction, "<verified-rdagent-coverage>", "exec"), namespace)

    def implementation(keys):
        index = pd.MultiIndex.from_tuples(keys, names=["datetime", "instrument"])
        return InMemoryFactor(pd.Series(0.0, index=index, dtype="float64"))

    evaluator = namespace["FactorIndexEvaluator"]()
    _, jaccard = evaluator.evaluate(implementation(candidate), implementation(expected))
    expected_set, candidate_set = set(expected), set(candidate)
    expected_duplicates = len(expected) - len(expected_set)
    candidate_duplicates = len(candidate) - len(candidate_set)
    return {
        "component": FACTOR_EVALUATOR,
        "rdagent_index_jaccard": jaccard,
        "expected_rows": len(expected),
        "candidate_rows": len(candidate),
        "expected_duplicate_rows": expected_duplicates,
        "candidate_duplicate_rows": candidate_duplicates,
        "missing_keys": len(expected_set - candidate_set),
        "extra_keys": len(candidate_set - expected_set),
        "exact_unique_roster_match": expected_duplicates == 0 and candidate_duplicates == 0 and expected_set == candidate_set,
    }


def fixed_worker(raw: bytes, embedded: dict[str, bytes] | None = None) -> dict:
    """Invoke calc_ic itself; the existing adapter supplies only validation and grouping guards."""
    source = verify_source(embedded=embedded)
    if sys.version.split()[0] != RUNTIME["python"]:
        raise ComparisonError("runtime_version_mismatch")
    namespace = {"__name__": "rdagent_pinned_qlib_ic"}
    try:
        exec(compile(source.extraction + b"\n" + source.adapter, "<verified-q-lib>", "exec"), namespace)
    except ImportError:
        raise ComparisonError("runtime_dependency_missing") from None
    pd, np, scipy = namespace["pd"], namespace["np"], namespace["scipy"]
    runtime = {"python": sys.version.split()[0], "numpy": np.__version__, "pandas": pd.__version__, "scipy": scipy.__version__}
    check_runtime(runtime)
    try:
        rows = namespace["parse_request"](raw)
    except namespace["AdapterError"] as exc:
        raise ComparisonError(f"invalid_panel: {exc}") from None
    coverage = _evaluate_factor_coverage(
        EXPECTED_KEYS, [(row["decision_utc_s"], row["instrument"]) for row in rows], source,
    )
    if coverage["exact_unique_roster_match"] is not True:
        raise ComparisonError("incompatible_factor_coverage")
    groups = {}
    for row in rows:
        groups.setdefault(row["decision_utc_s"], []).append(row)
    for group in groups.values():
        if (
            len({row["score"] for row in group}) < 2
            or len({row["forward_return"] for row in group}) < 2
            or not namespace["_pearson_range_valid"](group)
        ):
            raise ComparisonError("unsupported_comparison_panel")
    index = pd.MultiIndex.from_tuples(
        [(row["decision_utc_s"], row["instrument"]) for row in rows], names=["decision_utc_s", "instrument"],
    )
    scores = pd.Series([row["score"] for row in rows], index=index, dtype="float64")
    returns = pd.Series([row["forward_return"] for row in rows], index=index, dtype="float64")
    pearson, rank = namespace["calc_ic"](scores, returns, date_col="decision_utc_s", dropna=False)
    return {
        "runtime": runtime,
        "input_sha256": digest(raw),
        "engine": ENGINE,
        "engine_commit": BASELINE_QLIB_COMMIT,
        "coverage": coverage,
        "periods": [
            {
                "decision_utc_s": decision,
                "label_end_utc_s": group[0]["label_end_utc_s"],
                "sample_size": len(group),
                "pearson_ic": float(pearson.loc[decision]),
                "rank_ic": float(rank.loc[decision]),
            }
            for decision, group in groups.items()
        ],
    }


def new_resource_usage() -> dict:
    def unstarted() -> dict:
        return {"state": "not_started", "exit_code": None, "wall_ns": None,
                "user_cpu_us": None, "system_cpu_us": None}

    return {
        "method": "linux_wait4",
        "cpu_scope": "child_and_descendants_it_reaped",
        "wall_scope": "monotonic_before_launch_through_observed_reap",
        "arms": {"baseline": unstarted(), "current": unstarted()},
    }


def wait_measured(child: subprocess.Popen, usage: dict, start_ns: int,
                  state: str, deadline: float | None) -> int:
    # wait4 targets one PID, even when another thread reaps unrelated children.
    while True:
        pid, status, used = os.wait4(child.pid, 0 if deadline is None else os.WNOHANG)
        if pid:
            # We own the wait here. Keep Popen's context manager from reaping it again.
            child.returncode = os.waitstatus_to_exitcode(status)
            usage.update(state=state, exit_code=child.returncode, wall_ns=time.monotonic_ns() - start_ns,
                         user_cpu_us=round(used.ru_utime * 1_000_000),
                         system_cpu_us=round(used.ru_stime * 1_000_000))
            return child.returncode
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(child.args, TIMEOUT_SECONDS)
        time.sleep(min(0.005, remaining))


def capture(command: list[str], raw: bytes, name: str, usage: dict | None = None) -> dict:
    path = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", os.defpath)
    env = {"PATH": path, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
    with tempfile.TemporaryDirectory(prefix="alphalab-ic-comparison-") as directory, tempfile.TemporaryFile() as stdin:
        stdin.write(raw)
        stdin.seek(0)
        start_ns = time.monotonic_ns()
        try:
            process = subprocess.Popen(command, cwd=directory, stdin=stdin, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, env=env, start_new_session=True)
        except OSError:
            if usage is not None:
                usage.update(state="launch_failed", exit_code=None, wall_ns=None,
                             user_cpu_us=None, system_cpu_us=None)
            raise
        with process as child, selectors.DefaultSelector() as streams:
            output, diagnostic = bytearray(), bytearray()
            deadline = time.monotonic() + TIMEOUT_SECONDS
            complete = False
            stop_reason = "interrupted"
            try:
                streams.register(child.stdout, selectors.EVENT_READ, (output, MAX_OUTPUT))
                streams.register(child.stderr, selectors.EVENT_READ, (diagnostic, MAX_DIAGNOSTIC))
                while streams.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(child.args, TIMEOUT_SECONDS)
                    events = streams.select(remaining)
                    if not events:
                        raise subprocess.TimeoutExpired(child.args, TIMEOUT_SECONDS)
                    for key, _ in events:
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            streams.unregister(key.fileobj)
                            continue
                        destination, limit = key.data
                        destination.extend(chunk)
                        if len(destination) > limit:
                            stop_reason = "output_limit"
                            raise ComparisonError(f"{name}_output_too_large")
                if usage is None:
                    code = child.wait(timeout=max(0, deadline - time.monotonic()))
                else:
                    code = wait_measured(child, usage, start_ns, "exited", deadline)
                complete = True
            except subprocess.TimeoutExpired:
                stop_reason = "timed_out"
                raise ComparisonError(f"{name}_timed_out") from None
            finally:
                if not complete:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    if usage is not None and child.returncode is None:
                        wait_measured(child, usage, start_ns, stop_reason, None)
    if code != 0:
        if name == "baseline":
            try:
                error = json.loads(diagnostic).get("error", "")
            except (ValueError, AttributeError):
                error = ""
            if isinstance(error, str) and re.fullmatch(r"[a-z0-9_ :]+", error) and len(error) <= 96:
                raise ComparisonError(error)
        raise ComparisonError(f"{name}_execution_failed")
    try:
        value = json.loads(output)
    except (ValueError, RecursionError):
        raise ComparisonError(f"{name}_invalid_receipt") from None
    if not isinstance(value, dict):
        raise ComparisonError(f"{name}_invalid_receipt")
    return value


def verify_current(current: dict, source: VerifiedSource, input_sha256: str) -> None:
    if (
        current.get("engine") != ENGINE
        or current.get("engine_commit") != CURRENT_QLIB_COMMIT
        or current.get("worker_sha256") != source.current_worker_sha256
        or current.get("input_sha256") != input_sha256
        or current.get("synthetic_only") is not True
        or current.get("research_validated") is not False
        or current.get("deployment_permitted") is not False
    ):
        raise ComparisonError("current_provenance_mismatch")
    check_runtime(current.get("runtime"))


def compare_periods(baseline: list, current: list) -> tuple[list[dict], bool]:
    if not isinstance(baseline, list) or not isinstance(current, list) or len(baseline) != len(current) or not baseline:
        raise ComparisonError("comparison_period_mismatch")
    detailed = []
    fields = ("decision_utc_s", "label_end_utc_s", "sample_size")
    for old, new in zip(baseline, current, strict=True):
        if not isinstance(old, dict) or not isinstance(new, dict) or any(old.get(field) != new.get(field) for field in fields):
            raise ComparisonError("comparison_period_mismatch")
        item = {field: old[field] for field in fields}
        for metric in ("pearson_ic", "rank_ic"):
            numbers = (old.get(metric), new.get(metric))
            if any(type(number) not in (int, float) or not math.isfinite(number) for number in numbers):
                raise ComparisonError("comparison_metric_undefined")
            delta = abs(numbers[0] - numbers[1])
            item[metric] = {"baseline": numbers[0], "current": numbers[1], "absolute_difference": delta}
        detailed.append(item)
    matched = all(
        item[metric]["absolute_difference"] <= ABSOLUTE_TOLERANCE
        for item in detailed for metric in ("pearson_ic", "rank_ic")
    )
    return detailed, matched


def compare(raw: bytes, binary: Path, resource_usage: dict | None = None) -> dict:
    if not raw or len(raw) > MAX_INPUT:
        raise ComparisonError("invalid_panel_size")
    source = verify_source()
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ComparisonError("current_binary_unavailable")
    arms = resource_usage["arms"] if resource_usage is not None else {}
    baseline = capture([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--baseline-worker"],
                       raw, "baseline", arms.get("baseline"))
    check_runtime(baseline.get("runtime"))
    input_sha256 = digest(raw)
    if (
        baseline.get("input_sha256") != input_sha256
        or baseline.get("engine") != ENGINE
        or baseline.get("engine_commit") != BASELINE_QLIB_COMMIT
        or not isinstance(baseline.get("coverage"), dict)
        or baseline["coverage"].get("exact_unique_roster_match") is not True
    ):
        raise ComparisonError("baseline_provenance_mismatch")
    current = capture([str(binary.resolve()), "research-ic"], raw, "current", arms.get("current"))
    verify_current(current, source, input_sha256)
    periods, matched = compare_periods(baseline.get("periods"), current.get("periods"))
    return {
        "schema_version": 1,
        "scope": "synthetic_rdagent_pinned_qlib_ic_comparison",
        "status": "matched" if matched else "mismatched",
        "input_sha256": input_sha256,
        "runtime": baseline["runtime"],
        "absolute_tolerance": ABSOLUTE_TOLERANCE,
        "periods": periods,
        "coverage": baseline["coverage"],
        "source": source.evidence(),
        "executed": {
            "baseline": "direct extracted upstream qlib.contrib.eva.alpha.calc_ic",
            "coverage": FACTOR_EVALUATOR,
            "current": "AlphaLab Rust research-ic fixed Qlib worker",
        },
        "full_rdagent_workflow_executed": False,
        "controlled_baseline_study": "NOT_RUN",
        "costs": {"model_calls": 0, "paid_api_cost_usd": 0, "data_downloads": 0},
        "provenance": "RECONSTRUCTED_FROM_CHAT",
        "synthetic_only": True,
        "research_validated": False,
        "deployment_permitted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/alpha-lab")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verify-source", action="store_true", help="Verify offline provenance without calculating.")
    modes.add_argument("--baseline-worker", action="store_true", help=argparse.SUPPRESS)
    modes.add_argument("--measure-resources", action="store_true",
                       help="Include observed Linux process CPU and wall times for each component arm.")
    args = parser.parse_args()
    usage = new_resource_usage() if args.measure_resources else None
    raw = None
    try:
        if usage is not None and (sys.platform != "linux" or not hasattr(os, "wait4")):
            raise ComparisonError("linux_wait4_unavailable")
        if args.verify_source:
            receipt = verify_source().evidence()
        else:
            raw = sys.stdin.buffer.read(MAX_INPUT + 1)
            receipt = fixed_worker(raw) if args.baseline_worker else compare(raw, args.binary, usage)
        if usage is not None:
            receipt["resource_usage"] = usage
        print(json.dumps(receipt, allow_nan=False, indent=2))
    except (ComparisonError, OSError, ValueError, ArithmeticError) as exc:
        failure = {"error": str(exc) if isinstance(exc, ComparisonError) else "comparison_execution_failed"}
        if usage is not None:
            failure.update(resource_usage=usage,
                           input_sha256=digest(raw) if raw is not None and len(raw) <= MAX_INPUT else None,
                           synthetic_only=True, controlled_baseline_study="NOT_RUN",
                           research_validated=False, deployment_permitted=False)
        print(json.dumps(failure), file=sys.stderr)
        return 2
    return 1 if receipt.get("status") == "mismatched" else 0


if __name__ == "__main__":
    raise SystemExit(main())
