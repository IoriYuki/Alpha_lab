#!/usr/bin/env python3
"""Fixed synthetic factor construction; standard library only, no dynamic expressions."""
import argparse
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve()
FIXTURES = ROOT / "examples/research"
RAW_SOURCE = "SYNTHETIC_FACTOR_RECIPE_RAW_SOURCE"
VERSION = "weighted-raw-difference-v1"
ENGINE_COMMIT = "8a165037314818e6d6b93dc165841e5582063a74"
WORKER_SHA256 = "f5ae27955e1ec49a6ba92bdeea6e4525b037db2dbfade8efa87358a28a673c77"
ORIGINAL_SHA256 = {
    "raw-signals.json": "9e551e6194f7ce117e9b607ffb3954b90a0bfa6e6fca3735ffa98acb5a266f3e",
    "roster.json": "647081e697bdc0ef072208a38feab83a9294dd4f96e27e8b237344474be4597b",
    "prices.json": "b57df84927e72dc1a29ed3f958fd34b72b577e32012ac4af1b5fd98186ca2a6e",
    "base-query.json": "308c2a1f4658aa4fad6a2926617a73fb26e38a2a20bd9879094ce10db030ec9b",
}
AST = {
    'op': 'subtract',
    'left': {
        'op': 'multiply',
        'parameter': 'left_weight',
        'input': {'op': 'input_field', 'source_id': RAW_SOURCE, 'field': 'raw_a'},
    },
    'right': {
        'op': 'multiply',
        'parameter': 'right_weight',
        'input': {'op': 'input_field', 'source_id': RAW_SOURCE, 'field': 'raw_b'},
    },
}
FLAGS = {"synthetic_only": True, "research_validated": False, "deployment_permitted": False}
LIMIT = 256 * 1024

class Blocked(ValueError):
    pass

def require(condition, code):
    if not condition:
        raise Blocked(code)

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate_json_key")
        result[key] = value
    return result

def decode(raw):
    require(len(raw) <= LIMIT, "input_size_limit")
    try:
        return json.loads(
            raw,
            object_pairs_hook=pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(Blocked('nonfinite_json')),
        )
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise Blocked("invalid_json") from exc

def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= LIMIT, "unsafe_input_file")
        value = source.read(LIMIT + 1)
    require(len(value) <= LIMIT, "input_size_limit")
    return value

def write(directory, name, raw):
    fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as target:
        target.write(raw)
        target.flush()
        os.fsync(target.fileno())

def integer(value, low, high):
    return type(value) is int and low <= value <= high

def recipe(parameters):
    require(
        (
            set(parameters) == {'left_weight', 'right_weight'}
            and all((integer(v, 0, 10) for v in parameters.values()))
            and any(parameters.values())
        ),
        'invalid_parameters',
    )
    body = {"version": VERSION, "ast": AST, "parameters": parameters}
    return {
        **body,
        'ast_sha256': sha(canonical(AST)),
        'parameters_sha256': sha(canonical(parameters)),
        'factor_sha256': sha(canonical(body)),
    }

def prepare(raw_bytes, roster_bytes, prices_bytes, base_query_bytes, parameters):
    """One fixed vintage per field. Unknown clocks or any missing member block all scores."""
    fixed = recipe(parameters)
    raw, roster, prices, query = map(decode, (raw_bytes, roster_bytes, prices_bytes, base_query_bytes))
    require(type(raw) is dict and set(raw) == {"schema_version", "mode", "source_id", "records"}, "invalid_raw_schema")
    require(
        (
            integer(raw['schema_version'], 1, 1)
            and raw['mode'] == 'synthetic_asof'
            and raw['source_id'] == RAW_SOURCE
        ),
        'invalid_raw_source',
    )
    require(query["schema_version"] == 1 and query["mode"] == "synthetic_pit_ic", "invalid_query")
    require(
        (
            query['roster_sha256'] == sha(roster_bytes)
            and query['price_snapshot_sha256'] == sha(prices_bytes)
        ),
        'template_binding_mismatch',
    )
    require(
        (
            roster['source_id'] == query['roster_source_id']
            and roster['universe_id'] == query['universe_id']
        ),
        'roster_binding_mismatch',
    )
    decision, period = query["decision_utc_s"], query["score_period_end_utc_s"]
    require(integer(period, 0, 2**53-1) and integer(decision, period, 2**53-1), "invalid_query_clock")
    for key in ("published_at_utc_s", "received_at_utc_s"):
        require(integer(roster.get(key), 0, decision), "roster_clock_unavailable")
    require(roster["effective_from_utc_s"] <= decision < roster["effective_until_utc_s"], "roster_not_effective")
    members = roster["members"]
    require(
        (
            type(members) is list
            and 3 <= len(members) <= 32
            and len(set(members)) == len(members)
            and all((type(m) is str and m.startswith('SYNTHETIC_') for m in members))
        ),
        'invalid_roster',
    )
    members = sorted(members)
    require(type(raw["records"]) is list and len(raw["records"]) <= 64, "raw_record_limit")
    selected = {}
    for record in raw["records"]:
        require(
            (
                type(record) is dict
                and set(record) == {'key', 'revision', 'published_at_utc_s', 'received_at_utc_s', 'state', 'value'}
            ),
            'invalid_raw_record',
        )
        key = record["key"]
        require(type(key) is dict and set(key) == {"instrument", "field", "period_end_utc_s"}, "invalid_raw_key")
        require(
            (
                key['instrument'] in members
                and key['field'] in ('raw_a', 'raw_b')
                and key['period_end_utc_s'] == period
            ),
            'unexpected_raw_key',
        )
        identity = (key["instrument"], key["field"])
        require(identity not in selected and integer(record["revision"], 1, 1), "duplicate_or_unsupported_revision")
        require(
            record['state'] == 'value' and integer(record['value'], -1000000, 1000000),
            'missing_or_invalid_raw_value',
        )
        for clock in ("published_at_utc_s", "received_at_utc_s"):
            require(integer(record[clock], period, decision), "raw_clock_unavailable")
        selected[identity] = record
    require(
        set(selected) == {(member, field) for member in members for field in ('raw_a', 'raw_b')},
        'incomplete_raw_coverage',
    )
    records, lineage = [], []
    for member in members:
        left, right = selected[member, "raw_a"], selected[member, "raw_b"]
        # This generator executes only this declared fixed integer expression.
        value = parameters["left_weight"] * left["value"] - parameters["right_weight"] * right["value"]
        published = max(left["published_at_utc_s"], right["published_at_utc_s"])
        received = max(left["received_at_utc_s"], right["received_at_utc_s"])
        records.append(
            {
                'key': {
                    'instrument': member,
                    'field': 'generated_weighted_difference',
                    'period_end_utc_s': period,
                },
                'revision': 1,
                'published_at_utc_s': published,
                'received_at_utc_s': received,
                'state': 'value',
                'value': value,
            },
        )
        lineage.append(
            {
                'instrument': member,
                'raw_fields': ['raw_a', 'raw_b'],
                'raw_revisions': [1, 1],
                'published_at_utc_s': published,
                'received_at_utc_s': received,
            },
        )
    source = "SYNTHETIC_FACTOR_RECIPE_SCORE_" + fixed["factor_sha256"]
    scores = {"schema_version": 1, "mode": "synthetic_asof", "source_id": source, "records": records}
    score_bytes = canonical(scores)
    query = dict(
        query,
        score_source_id=source,
        score_field='generated_weighted_difference',
        score_snapshot_sha256=sha(score_bytes),
    )
    return {
        'recipe': fixed,
        'scores': scores,
        'scores_bytes': score_bytes,
        'query': query,
        'query_bytes': canonical(query),
        'lineage': lineage,
    }

def ranks(values):
    result = []
    for current in values:
        below = sum(value < current for value in values)
        tied = sum(value == current for value in values)
        result.append(Fraction(2 * below + tied + 1, 2))
    return result

def correlation(xs, ys):
    n = len(xs)
    x = [v-sum(xs)/n for v in xs]
    y = [v-sum(ys)/n for v in ys]
    xx, yy = sum(v*v for v in x), sum(v*v for v in y)
    return None if not xx or not yy else float(sum(a*b for a, b in zip(x, y))) / math.sqrt(float(xx*yy))

def independently_check(prepared, raw_bytes, roster_bytes, prices_bytes, receipt):
    """Separate Fraction calculation from archived raw fields; never treats score output as truth."""
    raw, roster, prices = map(decode, (raw_bytes, roster_bytes, prices_bytes))
    members = sorted(roster["members"])
    query, parameters = prepared["query"], prepared["recipe"]["parameters"]
    values = {(r["key"]["instrument"], r["key"]["field"]): Fraction(r["value"]) for r in raw["records"]}
    expected = [
        Fraction(parameters["left_weight"]) * values[member, "raw_a"]
        - Fraction(parameters["right_weight"]) * values[member, "raw_b"]
        for member in members
    ]
    require(expected == [Fraction(r["value"]) for r in prepared["scores"]["records"]], "independent_score_mismatch")
    require(
        receipt.get('status') == 'computed' and all((receipt.get(k) == v for k, v in FLAGS.items())),
        'calculation_not_computed',
    )
    require(
        receipt['query_sha256'] == sha(prepared['query_bytes']) and receipt['bindings'] == query,
        'receipt_binding_mismatch',
    )
    calculation = receipt["calculation"]
    require(
        calculation["engine"] == "qlib.calc_ic"
        and calculation["engine_commit"] == ENGINE_COMMIT
        and calculation["worker_sha256"] == WORKER_SHA256
        and calculation["input_sha256"] == sha(canonical(receipt["worker_input"]))
        and all(calculation.get(k) == v for k, v in FLAGS.items()),
        "worker_identity_mismatch",
    )
    indices = {}
    for record in prices["records"]:
        key = record["key"]
        require(
            (
                key['field'] == 'total_return_index'
                and record['revision'] == 1
                and record['state'] == 'value'
                and integer(record['value'], 0, 1000000)
            ),
            'unsupported_price_original',
        )
        tick = key["period_end_utc_s"]
        require(tick in (query["decision_utc_s"], query["label_end_utc_s"]), "unexpected_label_horizon")
        cutoff = query["decision_utc_s"] if tick == query["decision_utc_s"] else query["evaluation_utc_s"]
        require(
            all((integer(record[c], tick, cutoff) for c in ('published_at_utc_s', 'received_at_utc_s'))),
            'price_clock_unavailable',
        )
        pair = (key["instrument"], tick)
        require(pair not in indices, "duplicate_price")
        indices[pair] = Fraction(record["value"])
    require(
        set(indices) == {(m, tick) for m in members for tick in (query['decision_utc_s'], query['label_end_utc_s'])},
        'incomplete_price_coverage',
    )
    returns = []
    for member in members:
        entry = indices[member, query["decision_utc_s"]]
        require(entry > 0, "nonpositive_entry")
        returns.append((indices[member, query["label_end_utc_s"]]-entry)/entry)
    observations = receipt["worker_input"]["observations"]
    require(
        len(observations) == len(members) and [o['instrument'] for o in observations] == members,
        'worker_coverage_mismatch',
    )
    for index, row in enumerate(observations):
        require(
            (
                Fraction(row['score']) == expected[index]
                and abs(row['forward_return'] - float(returns[index])) <= 1e-12
            ),
            'worker_value_mismatch',
        )
        require(
            (
                row['decision_utc_s'] == query['decision_utc_s']
                and row['label_end_utc_s'] == query['label_end_utc_s']
            ),
            'worker_horizon_mismatch',
        )
        clocks = prepared["lineage"][index]
        require(
            row["score_available_utc_s"] == max(
                clocks["published_at_utc_s"], clocks["received_at_utc_s"]
            ),
            'worker_clock_mismatch',
        )
    period = receipt["calculation"]["periods"][0]
    require(
        len(receipt['calculation']['periods']) == 1 and period['sample_size'] == len(members),
        'calculation_coverage_mismatch',
    )
    calculated = {"pearson_ic": correlation(expected, returns), "rank_ic": correlation(ranks(expected), ranks(returns))}
    for name, expected_metric in calculated.items():
        actual = period[name]
        if expected_metric is None:
            matched = actual is None
        else:
            matched = (
                type(actual) in (int, float)
                and math.isfinite(actual)
                and math.isclose(actual, expected_metric, abs_tol=1e-12, rel_tol=1e-12)
            )
        require(matched, "independent_metric_mismatch")
    return {
        'status': 'matched',
        'method': 'independent_fraction_expression_and_correlations',
        'sample_size': len(members),
        'scores': [int(v) for v in expected],
        'metrics': calculated,
        'numeric_tolerance': 1e-12,
        **FLAGS,
    }

def engine(query_bytes, output):
    binary = ROOT / "target/release/alpha-lab"
    require(binary.is_file() and not binary.is_symlink(), "existing_engine_unavailable")
    binary_sha = sha(binary.read_bytes())
    process = subprocess.run(
        [
            str(binary),
            'research-pit-ic',
            '--roster',
            str(output / 'roster.json'),
            '--scores',
            str(output / 'scores.json'),
            '--prices',
            str(output / 'prices.json'),
        ],
        input=query_bytes,
        capture_output=True,
        timeout=30,
        check=False,
    )
    require(process.returncode == 0 and len(process.stdout) <= LIMIT, "existing_engine_failed")
    require(sha(binary.read_bytes()) == binary_sha, "engine_changed_during_run")
    return process.stdout, binary_sha

def binary_identity():
    """Attest only the presently available local file, not an archived build provenance."""
    binary = ROOT / "target/release/alpha-lab"
    require(binary.is_file() and not binary.is_symlink(), "existing_engine_unavailable")
    return sha(binary.read_bytes())

def source_trust(originals, variant):
    for name, raw in originals.items():
        if name != "raw-signals.json" or not variant:
            require(sha(raw) == ORIGINAL_SHA256[name], "bundled_original_changed")
    return {
        "raw": "caller_supplied_synthetic_variant" if variant else "pinned_bundled_synthetic",
        "reference_documents": "pinned_project_synthetic_originals",
        "historical_market_authenticity": False,
    }

def data_version(originals):
    documents = [
        {"slot": name, "sha256": sha(originals[name])}
        for name in ("prices.json", "raw-signals.json", "roster.json")
    ]
    payload = {"version": "factor-recipe-originals-v1", "documents": documents}
    return {**payload, "sha256": sha(canonical(payload))}

def execution_input_sha(artifacts):
    names = ("query.json", "roster.json", "scores.json", "prices.json")
    return sha(canonical({name: artifacts[name] for name in names}))

def run(output, raw_path=None, parameters=None, question="Synthetic weighted raw-signal difference"):
    if parameters is None:
        parameters = {"left_weight": 1, "right_weight": 1}
    fixed = recipe(parameters)
    require(
        (
            type(question) is str
            and 0 < len(question) <= 500
            and question.strip()
            and not any((ord(c) < 32 or ord(c) == 127 for c in question))
        ),
        'invalid_question',
    )
    output = Path(output)
    output.mkdir(mode=0o700)  # exclusive: never replaces an existing experiment
    originals = {
        'raw-signals.json': read(raw_path or FIXTURES / 'factor-recipe/raw-signals.synthetic.json'),
        'roster.json': read(FIXTURES / 'pit-ic/roster.synthetic.json'),
        'prices.json': read(FIXTURES / 'pit-ic/prices.synthetic.json'),
        'base-query.json': read(FIXTURES / 'pit-ic/query.synthetic.json'),
    }
    artifacts = {}
    for name, value in originals.items():
        write(output, name, value)
        artifacts[name] = sha(value)
    trust = source_trust(originals, variant=raw_path is not None)
    manifest = {
        'schema_version': 1,
        'scope': 'synthetic_generated_factor_recipe',
        'provenance': 'RECONSTRUCTED_FROM_CHAT',
        'question': question,
        'question_sha256': sha(question.encode()),
        'recipe': fixed,
        'data': data_version(originals),
        'generator_sha256': sha(HERE.read_bytes()),
        'clock_semantics': (
            'Synthetic maximum input availability, not evidence that '
            'derived scores were historically published.'
        ),
        'status': 'blocked',
        'error': None,
        'execution': None,
        'independent_verification': None,
        'artifacts': artifacts,
        **FLAGS,
    }
    manifest["source_trust"] = trust
    engine_requested = False
    try:
        prepared = prepare(
            originals['raw-signals.json'],
            originals['roster.json'],
            originals['prices.json'],
            originals['base-query.json'],
            parameters,
        )
        generated = {
            "scores.json": prepared["scores_bytes"],
            "query.json": prepared["query_bytes"],
            "lineage.json": canonical(prepared["lineage"]),
        }
        for name, value in generated.items():
            write(output, name, value)
            artifacts[name] = sha(value)
        engine_requested = True
        result_bytes, binary_sha = engine(prepared["query_bytes"], output)
        write(output, "receipt.json", result_bytes)
        artifacts["receipt.json"] = sha(result_bytes)
        receipt = decode(result_bytes)
        manifest["execution"] = {
            'engine': 'existing_research_pit_ic',
            'binary_sha256': binary_sha,
            'input_sha256': execution_input_sha(artifacts),
            'output_sha256': sha(result_bytes),
            'receipt_status': receipt['status'],
        }
        if receipt["status"] == "blocked":
            raise Blocked("existing_pit_blocked")
        manifest["independent_verification"] = independently_check(
            prepared,
            originals['raw-signals.json'],
            originals['roster.json'],
            originals['prices.json'],
            receipt,
        )
        manifest["status"] = "computed"
    except (Blocked, subprocess.TimeoutExpired, OSError, KeyError, TypeError) as exc:
        if isinstance(exc, Blocked):
            manifest["error"] = str(exc)
        elif isinstance(exc, subprocess.TimeoutExpired):
            manifest["error"] = "existing_engine_timeout"
        else:
            manifest["error"] = "recipe_io_or_engine_contract_failed"
        if (engine_requested and manifest["error"] != "existing_pit_blocked") or not isinstance(exc, Blocked):
            manifest["status"] = "failed"
    envelope = {"manifest": manifest, "manifest_sha256": sha(canonical(manifest))}
    write(output, "manifest.json", canonical(envelope))
    return envelope

def verify(output):
    output = Path(output)
    envelope = decode(read(output/"manifest.json"))
    manifest = envelope["manifest"]
    require(envelope["manifest_sha256"] == sha(canonical(manifest)), "manifest_hash_mismatch")
    require(
        (
            manifest['scope'] == 'synthetic_generated_factor_recipe'
            and manifest['generator_sha256'] == sha(HERE.read_bytes())
            and all((manifest[k] == v for k, v in FLAGS.items()))
        ),
        'unsupported_recipe_receipt',
    )
    names = {
        'raw-signals.json',
        'roster.json',
        'prices.json',
        'base-query.json',
        'scores.json',
        'query.json',
        'lineage.json',
        'receipt.json',
    }
    require(set(manifest["artifacts"]) <= names, "unexpected_artifact")
    artifacts = {name: read(output/name) for name in manifest["artifacts"]}
    require(
        all((sha(value) == manifest['artifacts'][name] for name, value in artifacts.items())),
        'artifact_hash_mismatch',
    )
    require(manifest["status"] == "computed" and set(artifacts) == names, "no_completed_recipe")
    variant = manifest["source_trust"]["raw"] == "caller_supplied_synthetic_variant"
    original_names = ("raw-signals.json", "roster.json", "prices.json", "base-query.json")
    original_bytes = {name: artifacts[name] for name in original_names}
    require(manifest["source_trust"] == source_trust(original_bytes, variant), "source_trust_mismatch")
    require(manifest["question_sha256"] == sha(manifest["question"].encode()), "question_hash_mismatch")
    require(manifest["data"] == data_version(original_bytes), "data_version_mismatch")
    prepared = prepare(
        artifacts['raw-signals.json'],
        artifacts['roster.json'],
        artifacts['prices.json'],
        artifacts['base-query.json'],
        manifest['recipe']['parameters'],
    )
    require(
        (
            prepared['recipe'] == manifest['recipe']
            and prepared['scores_bytes'] == artifacts['scores.json']
            and prepared['query_bytes'] == artifacts['query.json']
            and canonical(prepared['lineage']) == artifacts['lineage.json']
        ),
        'generated_artifact_mismatch',
    )
    checked = independently_check(
        prepared,
        artifacts['raw-signals.json'],
        artifacts['roster.json'],
        artifacts['prices.json'],
        decode(artifacts['receipt.json']),
    )
    require(checked == manifest["independent_verification"], "verification_mismatch")
    require(manifest["execution"]["output_sha256"] == sha(artifacts["receipt.json"]), "execution_hash_mismatch")
    require(
        manifest["execution"]["engine"] == "existing_research_pit_ic"
        and manifest["execution"]["receipt_status"] == "computed"
        and manifest["execution"]["input_sha256"] == execution_input_sha(manifest["artifacts"]),
        "execution_hash_mismatch",
    )
    current_binary = binary_identity()
    require(manifest["execution"]["binary_sha256"] == current_binary, "binary_identity_mismatch")
    return {
        'schema_version': 1,
        'scope': 'synthetic_factor_recipe_recheck',
        'status': 'matched',
        'manifest_sha256': envelope['manifest_sha256'],
        'factor_sha256': manifest['recipe']['factor_sha256'],
        'engine_identity': {
            'status': 'matched_current_file',
            'binary_sha256': current_binary,
            'archival_build_attestation': False,
        },
        'independent_verification': checked,
        **FLAGS,
    }

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("run")
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--raw", type=Path)
    create.add_argument("--left-weight", type=int, default=1)
    create.add_argument("--right-weight", type=int, default=1)
    create.add_argument("--question", default="Synthetic weighted raw-signal difference")
    check = actions.add_parser("verify"); check.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "run":
            parameters = {"left_weight": args.left_weight, "right_weight": args.right_weight}
            result = run(args.output, args.raw, parameters, args.question)
        else:
            result = verify(args.output)
        print(canonical(result).decode())
        if args.action == "run" and result["manifest"]["status"] != "computed":
            return 2
    except (Blocked, OSError, KeyError, TypeError, ValueError) as exc:
        print(
            json.dumps(
                {
                    'error': str(exc) if isinstance(exc, Blocked) else 'recipe_io_or_contract_failed',
                    **FLAGS,
                },
            ),
            file=sys.stderr,
        )
        return 2
    return 0

if __name__ == "__main__":
    sys.exit(main())
