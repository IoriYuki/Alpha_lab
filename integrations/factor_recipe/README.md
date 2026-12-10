# Fixed, executable synthetic factor recipe

RECONSTRUCTED_FROM_CHAT / SYNTHETIC ONLY. This new recipe declares and executes
`left_weight * raw_a - right_weight * raw_b`. It does not infer, recover, or add a
formula to any previously archived score field. Both weights are integers from
0 through 10, with at least one nonzero. There is no expression string, `eval`,
code generation, arbitrary command, new dependency, network request, or database
access.

The raw inputs are new hand-authored synthetic literals in
[`raw-signals.synthetic.json`](../../examples/research/factor-recipe/raw-signals.synthetic.json).
The two fields share period 100; their publication/receipt clocks are 200/210 and
205/220. At decision 300 the complete original three-member roster is required,
including `SYNTHETIC_C_DELISTED_AFTER_300`. Default weights produce scores 1, 2, 4.
No member or missing field can be silently omitted. Null/late clocks, missing
values, duplicate keys, extra instruments, and revisions other than the single
supported vintage block generation before the engine starts.

## Run and inspect

Use the existing built `target/release/alpha-lab`; this tool does not rebuild it.
The project must already have the Python dependencies required by the existing
fixed Qlib worker. The generator itself uses only the Python standard library.

```bash
alpha_recipe_parent=$(mktemp -d /tmp/alpha-factor-recipe.XXXXXX)
python3 -I -B integrations/factor_recipe/cli.py run \
  --output "$alpha_recipe_parent/run"
python3 -I -B integrations/factor_recipe/cli.py verify "$alpha_recipe_parent/run"
python3 -I -B tests/test_factor_recipe.py
```

`run` requires a new output directory and never overwrites an experiment. It
archives raw inputs, generated scores, a rebound query, lineage, the exact engine
stdout, and a hash-bound manifest. It calls only the existing fixed
`research-pit-ic` command, with the query on stdin and the generated files as
arguments. The original project's query, scores, roster and prices are untouched.

`--left-weight`, `--right-weight`, `--question`, and optional `--raw` allow bounded
synthetic variations. A supplied raw file must satisfy the same strict source,
field, record, integer and clock contract. Its source is explicitly recorded as
`caller_supplied_synthetic_variant`, rather than trusted historical market data.
Default raw and all reference files are checked against predeclared byte hashes.
`computed` exits 0; `blocked` or `failed` exits 2 while retaining the manifest.
Data/availability blocks are distinct from engine, timeout and integrity failures.
Malformed CLI requests or unreadable inputs also exit 2; a failure before enough
inputs can be read may leave only a partial new output directory.

## Fingerprints and trust sources

The AST is source-qualified, and its version plus parameters define the factor
SHA-256. The manifest separately includes AST and parameter hashes. A question
rename changes only its provenance hash, not factor, data, scores or query hashes.
Changing a weight changes the factor identity. Changing a raw value or clock
changes the data/score hashes while retaining the same expression identity.
Data versions cover the sorted raw/roster/price byte-hash list; the query has its
own execution binding and is not silently treated as raw data.

| Original | Trust origin | Preset SHA-256 |
|---|---|---|
| New raw signals | Hand-authored engineering fixture | `9e551e6194f7ce117e9b607ffb3954b90a0bfa6e6fca3735ffa98acb5a266f3e` |
| Roster | Existing `examples/research/pit-ic/roster.synthetic.json` | `647081e697bdc0ef072208a38feab83a9294dd4f96e27e8b237344474be4597b` |
| Prices | Existing `examples/research/pit-ic/prices.synthetic.json` | `b57df84927e72dc1a29ed3f958fd34b72b577e32012ac4af1b5fd98186ca2a6e` |
| Base query | Existing `examples/research/pit-ic/query.synthetic.json` | `308c2a1f4658aa4fad6a2926617a73fb26e38a2a20bd9879094ce10db030ec9b` |

The reused Qlib `calc_ic` comes from Microsoft/Qlib commit
`8a165037314818e6d6b93dc165841e5582063a74`; existing source and MIT notices remain
in `third_party/qlib/`. The exact existing embedded worker SHA-256 is
`f5ae27955e1ec49a6ba92bdeea6e4525b037db2dbfade8efa87358a28a673c77`.
These repository-owned synthetic bytes and declared code identities are not
vendor authentication or proof of real market PIT coverage.

## Independent check and boundaries

The rechecker uses a separate `Fraction` calculation on archived raw columns,
not generated scores as its input truth. It checks full coverage, exact scores,
clocks, the total-return labels, worker input bindings, fixed Qlib worker identity,
Pearson IC and average-rank IC. Default results are `19 / sqrt(364)`
(approximately `0.9958705948858224`) and `1`, using all three members. Metric
comparison tolerance is explicitly `1e-12`; expression scores are exact integers.

`verify` writes nothing and starts no worker. It recomputes artifact, expression,
parameter, data and execution-input hashes. It checks the receipt's state and
fixed worker identity. It also requires the currently available fixed Rust binary
file to have the captured SHA and reports `matched_current_file`; it does not
claim an archived build attestation. A replaced binary or changed generator makes
this strict recheck fail, rather than silently accepting old provenance. Retain
the original source/binary separately if archival rechecking is required.

Derived score clocks are maxima of the source clocks in this synthetic example.
They represent hypothetical input availability, not a claim that the new score
was actually computed or published historically. Only one fixed vintage per field
is supported. This is neither a hostile-code sandbox nor a scheduler/approval
service. Hashes cannot defeat a fully privileged actor rewriting code and every
artifact together. No research adoption, transaction-cost, out-of-sample,
capacity, trading-rule or economic significance claim is made. Every receipt
keeps `research_validated` and `deployment_permitted` false.
