# AlphaLab

Rust control plane and synthetic quantitative research tools. The portfolio replay binds dated rosters and scores, applies fixed-lot trades, and checks every cash and share balance against the pinned Qlib position ledger.

The [implementation plan and acceptance records](docs/audit/p0-a/plan.md) track the P0–P2 milestones, including the approval workflow for a synthetic weighted factor and the optional calendar for portfolio replays.

Codex and other MCP clients can call `research_pit_ic` and `research_portfolio_replay` through the project-local stdio server. Each call returns the Rust receipt, including input hashes, evidence gaps and synthetic-only status. [Setup and tool contract](docs/RESEARCH_TOOLS.md)

To read an authorized synthetic factor catalog, the same MCP server offers `search_factors`, `get_factor`, and `get_replay_evidence`. These tools query stored definitions and replay evidence through the Site's catalog endpoint. [Local catalog setup and acceptance](docs/FACTOR_CATALOG.md)

To check whether an experiment has already run, use `search_research` in a
history-enabled session. It includes failed attempts retained after a retry.
Use `search_factor_history` to look up the same score input across different experiment names or data revisions.
`compare_factors` compares two specific attempts and explains incompatible
measurement conditions. [Research history and comparison](docs/RESEARCH_HISTORY.md)

Generate a new synthetic factor from two dated fields and independently recheck it,
or measure the contribution of a fixed portfolio overlay after trading costs.
[Runnable experiments and measured examples](docs/RESEARCH_EXPERIMENTS.md)

## Run the synthetic portfolio example

Use Linux with GNU timeout, Rust 1.85 or later and the Python dependencies in workers/qlib_ic/requirements.txt.

```sh
cargo build --release --locked
p=examples/research/portfolio
target/release/alpha-lab research-portfolio-replay --roster "$p/roster1.synthetic.json" --roster "$p/roster2.synthetic.json" --roster "$p/roster3.synthetic.json" --scores "$p/scores.synthetic.json" --quotes "$p/quotes.synthetic.json" < "$p/query.synthetic.json"
```

[Portfolio contract](docs/PORTFOLIO_REPLAY.md) | [Cost replay](docs/COST_REPLAY.md) | [Point-in-time IC](docs/PIT_IC.md) | [Project instructions](AGENTS.md) | [Qlib license](third_party/qlib/LICENSE)

The research fixtures and receipts in this snapshot cover synthetic engineering checks. Store private runtime data and credentials separately.

Use the [recoverable synthetic research run](docs/RESEARCH_RUNS.md) to submit a fixed Rust/Qlib calculation, approve its budget, and recover its stored evidence and attempt history by ID.

The [independent review workflow](docs/RESEARCH_AUDIT.md) can run entirely from the Rust backend and a dedicated reviewer MCP session. The [pinned RD-Agent/Qlib adapter](docs/RDAGENT_BASELINE.md) runs a local component comparison with synthetic inputs.
