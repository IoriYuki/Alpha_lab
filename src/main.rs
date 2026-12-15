use alpha_lab::{
    bridge, hooks, policy,
    store::{key_file, secure_read, Store},
    worker,
};
use anyhow::{ensure, Result};
use clap::{Parser, Subcommand};
use serde_json::{json, Value};
use std::{
    io::{self, Read},
    path::PathBuf,
};

#[derive(Parser)]
#[command(about = "Rust control plane: synthetic tasks and an opt-in native Site workspace.")]
struct Cli {
    #[arg(long, default_value = ".ral/rust-responsibility-v2", global = true)]
    state: PathBuf,
    #[command(subcommand)]
    command: Action,
}
#[derive(Subcommand)]
enum Action {
    /// Read the signed-in host's Codex weekly window without starting a model turn.
    CodexUsage,
    /// Check one synthetic research draft from stdin; never opens a state database.
    ResearchEvaluate,
    /// Count all frozen synthetic order intents across a reference and two quote interventions.
    ResearchOrderAudit {
        /// Inspect the pinned order protocol without running a numerical worker.
        #[arg(long)]
        plan_only: bool,
    },
    /// Inspect the frozen Qlib sizing protocol, or simulate exactly one synthetic rebalance.
    ResearchPortfolioOptimize {
        #[arg(
            long,
            required_unless_present = "plan_only",
            conflicts_with = "plan_only"
        )]
        case: Option<String>,
        /// Also size a hypothetical cash-only account at synthetic reference marks.
        #[arg(long, requires = "case", conflicts_with = "plan_only")]
        capital_minor: Option<u64>,
        #[arg(long)]
        plan_only: bool,
    },
    /// Simulate one synthetic cash entry against two levels of frozen liquidity.
    ResearchPortfolioDepth {
        #[arg(long, required_unless_present = "plan_only", conflicts_with = "plan_only", value_parser = ["gmv", "mvo"])]
        case: Option<String>,
        #[arg(long, requires = "case")]
        scenario: Option<String>,
        #[arg(long, requires = "case")]
        capital_minor: Option<u64>,
        #[arg(long)]
        plan_only: bool,
    },
    /// Check a proposed two-arm synthetic comparison from stdin before execution.
    ResearchBaselinePlan,
    /// Check frozen panel availability claims against a synthetic PIT recipe's original records.
    ResearchPanelClocks {
        #[arg(long, value_parser = ["pit_ic_v1", "pit_ic_late_v1"])]
        fixture: String,
    },
    /// Evaluate the two fixed IC components on three preregistered synthetic controls.
    ResearchSignalControls {
        /// Print the frozen design and executable identities without starting workers.
        #[arg(long)]
        plan_only: bool,
    },
    /// List metadata and exact input versions of the embedded synthetic recipes.
    ResearchDatasets,
    /// Compute Qlib cross-sectional IC and Rank IC for a synthetic JSON panel on stdin.
    ResearchIc,
    /// Rebalance a synthetic portfolio using dated PIT rosters and verify the full Qlib ledger.
    ResearchPortfolioReplay {
        #[arg(long, required = true)]
        roster: Vec<PathBuf>,
        #[arg(long)]
        scores: PathBuf,
        #[arg(long)]
        quotes: PathBuf,
        /// Optional synthetic calendar and sellability rules bound by the query digest.
        #[arg(long)]
        settlement: Option<PathBuf>,
        /// Use pinned Qlib risk_analysis on the completed after-fee NAV path.
        #[arg(long)]
        qlib_risk: bool,
    },
    /// Reconcile a synthetic, fee-adjusted round trip against Qlib's position ledger.
    ResearchCostReplay {
        #[arg(long)]
        roster: PathBuf,
        #[arg(long)]
        scores: PathBuf,
        #[arg(long)]
        quotes: PathBuf,
    },
    /// Evaluate Qlib IC using a pinned decision roster, PIT scores and equal-horizon index returns.
    ResearchPitIc {
        #[arg(long)]
        roster: PathBuf,
        #[arg(long)]
        scores: PathBuf,
        #[arg(long)]
        prices: PathBuf,
    },
    /// Select the synthetic observations available at a decision time. Reads a query from stdin.
    ResearchAsof {
        #[arg(long)]
        snapshot: PathBuf,
    },
    /// Select synthetic universe membership and observations at a decision time. Reads a query from stdin.
    ResearchUniverseAsof {
        #[arg(long)]
        roster: PathBuf,
        #[arg(long)]
        snapshot: PathBuf,
    },
    /// Check bundled synthetic source-use evidence, roster coverage and PIT clocks without opening state.
    ResearchSourceAdmission {
        #[arg(long)]
        roster: PathBuf,
        #[arg(long)]
        snapshot: PathBuf,
        /// Scenario time for evaluating synthetic use permission (Unix UTC seconds).
        #[arg(long)]
        use_at_utc_s: u64,
    },
    Init,
    Status,
    Demo,
    Checkpoint,
    SiteExport,
    Thread {
        label: String,
    },
    History {
        thread: String,
    },
    Message {
        thread: String,
        key: String,
        body: String,
    },
    Submit {
        thread: String,
        role: String,
        key: String,
        #[arg(long)]
        values: String,
    },
    Task {
        id: String,
    },
    Run {
        id: String,
    },
    VerifyCheckpoint {
        id: String,
    },
    Approve {
        id: String,
        #[arg(long)]
        operator_key_file: PathBuf,
        #[arg(long, default_value_t = 300.0)]
        ttl: f64,
    },
    Revoke {
        id: String,
        #[arg(long)]
        operator_key_file: PathBuf,
    },
    Recover {
        id: String,
        #[arg(long)]
        operator_key_file: PathBuf,
    },
    Bridge {
        #[arg(long, default_value_t = 8765)]
        port: u16,
    },
    Hook,
    /// Serve the separate Site workspace; native execution requires explicit opt-in.
    Workspace {
        #[arg(long)]
        directory: PathBuf,
        #[arg(long)]
        cwd: PathBuf,
        #[arg(long, default_value_t = 8766)]
        port: u16,
        #[arg(long)]
        enable_execution: bool,
        /// Enable the synthetic run service using a separate, private directory.
        #[arg(long)]
        research_state: Option<PathBuf>,
        /// Issue or reuse a submit/read-only research grant bound to this owner.
        #[arg(long, requires = "research_state")]
        research_agent_owner: Option<String>,
        /// Issue a cancel-only owner grant; requires a new or existing v2 research ledger.
        #[arg(long, requires = "research_state")]
        research_cancel_owner: Option<String>,
        /// Separate archive for scope-limited independent reviews of synthetic attempts.
        #[arg(long,requires_all=["research_state","audit_reviewer"])]
        audit_state: Option<PathBuf>,
        /// Principal named in the dedicated reviewer grant.
        #[arg(long, requires = "audit_state")]
        audit_reviewer: Option<String>,
        /// Read existing review evidence without accepting assignments or verification writes.
        #[arg(long, requires = "audit_state")]
        audit_read_only: bool,
        /// Issue separate read-only credentials for owner run receipts and assigned review evidence.
        #[arg(long, requires_all = ["research_agent_owner", "audit_reviewer"])]
        research_evidence_readers: bool,
    },
    #[command(hide = true)]
    Worker,
}
fn stdin_bytes() -> Result<Vec<u8>> {
    let mut input = Vec::new();
    io::stdin().take(65_537).read_to_end(&mut input)?;
    ensure!(input.len() <= 65_536, "input too large");
    Ok(input)
}
fn stdin_json() -> Result<Value> {
    Ok(serde_json::from_slice(&stdin_bytes()?)?)
}
fn execute(cli: Cli) -> Result<Option<Value>> {
    match cli.command {
        Action::CodexUsage => {
            return Ok(Some(alpha_lab::codex_usage::check(
                &std::env::current_dir()?
            )));
        }
        Action::ResearchPortfolioOptimize {
            ref case,
            capital_minor,
            ..
        } => {
            if let (Some(id), Some(capital)) = (case.as_deref(), capital_minor) {
                return Ok(Some(alpha_lab::asof::portfolio::optimizer::with_capital(
                    id, capital,
                )?));
            }
            return Ok(Some(alpha_lab::asof::portfolio::optimizer::evaluate(
                case.as_deref(),
            )?));
        }
        Action::ResearchPortfolioDepth {
            ref case,
            ref scenario,
            capital_minor,
            ..
        } => {
            return Ok(Some(
                alpha_lab::asof::portfolio::optimizer::depth::evaluate(
                    case.as_deref(),
                    scenario.as_deref(),
                    capital_minor,
                )?,
            ));
        }
        Action::ResearchOrderAudit { plan_only } => {
            return Ok(Some(alpha_lab::order_audit::evaluate(plan_only)?));
        }
        Action::ResearchSignalControls { plan_only } => {
            return Ok(Some(alpha_lab::signal_controls::evaluate(plan_only)?));
        }
        Action::ResearchPanelClocks { ref fixture } => {
            return Ok(Some(alpha_lab::asof::panel_clocks::evaluate(fixture)?));
        }
        Action::ResearchBaselinePlan => {
            return Ok(Some(alpha_lab::baseline_plan::evaluate(&stdin_bytes()?)?))
        }
        Action::ResearchIc => return Ok(Some(alpha_lab::qlib_ic::evaluate(&stdin_bytes()?)?)),
        Action::ResearchPortfolioReplay {
            ref roster,
            ref scores,
            ref quotes,
            ref settlement,
            qlib_risk,
        } => {
            ensure!(roster.len() <= 8, "expected at most eight decision rosters");
            let query = stdin_bytes()?;
            let rosters = roster
                .iter()
                .map(|path| secure_read(path))
                .collect::<Result<Vec<_>>>()?;
            let settlement_bytes = settlement.as_deref().map(secure_read).transpose()?;
            let evaluate = if qlib_risk {
                alpha_lab::qlib_risk::evaluate
            } else {
                alpha_lab::asof::portfolio::evaluate_with_settlement
            };
            return Ok(Some(evaluate(
                &query,
                &rosters,
                &secure_read(scores)?,
                &secure_read(quotes)?,
                settlement_bytes.as_deref(),
            )?));
        }
        Action::ResearchCostReplay {
            ref roster,
            ref scores,
            ref quotes,
        } => {
            let query = stdin_bytes()?;
            return Ok(Some(alpha_lab::asof::cost_replay::evaluate(
                &query,
                &secure_read(roster)?,
                &secure_read(scores)?,
                &secure_read(quotes)?,
            )?));
        }
        Action::ResearchPitIc {
            ref roster,
            ref scores,
            ref prices,
        } => {
            let query = stdin_bytes()?;
            return Ok(Some(alpha_lab::asof::pit_ic::evaluate(
                &query,
                &secure_read(roster)?,
                &secure_read(scores)?,
                &secure_read(prices)?,
            )?));
        }
        Action::ResearchAsof { ref snapshot } => {
            let query = stdin_bytes()?;
            let data = secure_read(snapshot)?;
            return Ok(Some(alpha_lab::asof::evaluate(&query, &data)?));
        }
        Action::ResearchUniverseAsof {
            ref roster,
            ref snapshot,
        } => {
            let query = stdin_bytes()?;
            let roster = secure_read(roster)?;
            let snapshot = secure_read(snapshot)?;
            return Ok(Some(alpha_lab::asof::universe::evaluate(
                &query, &roster, &snapshot,
            )?));
        }
        Action::ResearchSourceAdmission {
            ref roster,
            ref snapshot,
            use_at_utc_s,
        } => {
            return Ok(Some(alpha_lab::asof::source_admission::evaluate(
                &stdin_bytes()?,
                &secure_read(roster)?,
                &secure_read(snapshot)?,
                use_at_utc_s,
            )?));
        }
        Action::ResearchDatasets => {
            return Ok(Some(alpha_lab::research_fixtures::dataset_catalog()?))
        }
        Action::ResearchEvaluate => {
            return Ok(Some(alpha_lab::research::evaluate(&stdin_json()?)?))
        }
        Action::Workspace {
            ref directory,
            ref cwd,
            port,
            enable_execution,
            ref research_state,
            ref research_agent_owner,
            ref research_cancel_owner,
            ref audit_state,
            ref audit_reviewer,
            audit_read_only,
            research_evidence_readers,
        } => {
            let audit = audit_state.as_deref().zip(audit_reviewer.as_deref()).map(
                |(directory, reviewer)| alpha_lab::AuditOptions {
                    directory,
                    reviewer,
                    read_only: audit_read_only,
                },
            );
            alpha_lab::workspace::serve_with_evidence_readers(
                directory,
                cwd,
                port,
                enable_execution,
                research_state.as_deref(),
                research_agent_owner.as_deref(),
                research_cancel_owner.as_deref(),
                audit,
                research_evidence_readers,
            )?;
            return Ok(None);
        }
        Action::Worker => return Ok(Some(worker::execute(&stdin_json()?)?)),
        Action::Hook => return Ok(Some(hooks::handle(&stdin_json()?, &cli.state)?)),
        Action::Bridge { port } => {
            bridge::serve(&cli.state, port)?;
            return Ok(None);
        }
        _ => {}
    }
    let create = matches!(cli.command, Action::Init | Action::Demo);
    let s = Store::open(&cli.state, create)?;
    let result = match cli.command {
        Action::Init | Action::Status => s.status()?,
        Action::Demo => s.demo(&std::env::current_exe()?)?,
        Action::Thread { label } => json!({"thread":s.thread(&label)?}),
        Action::History { thread } => s.history(&thread)?,
        Action::Message { thread, key, body } => {
            s.message(&thread, &key, &body)?;
            json!({"ok":true})
        }
        Action::Submit {
            thread,
            role,
            key,
            values,
        } => {
            let payload =
                json!({"synthetic":true,"values":serde_json::from_str::<Value>(&values)?});
            json!({"task":s.submit(&thread,&role,policy::operation(&role)?,payload,&key)?})
        }
        Action::Task { id } => s.task(&id)?,
        Action::Run { id } => s.run(&id, &std::env::current_exe()?)?,
        Action::Approve {
            id,
            operator_key_file,
            ttl,
        } => {
            s.approve(&id, &key_file(&operator_key_file)?, ttl)?;
            json!({"ok":true})
        }
        Action::Revoke {
            id,
            operator_key_file,
        } => {
            s.revoke(&id, &key_file(&operator_key_file)?)?;
            json!({"ok":true})
        }
        Action::Recover {
            id,
            operator_key_file,
        } => {
            s.recover(&id, &key_file(&operator_key_file)?)?;
            json!({"ok":true})
        }
        Action::Checkpoint => json!({"checkpoint":s.checkpoint()?}),
        Action::VerifyCheckpoint { id } => s.verify_checkpoint(&id)?,
        Action::SiteExport => s.snapshot()?,
        _ => unreachable!(),
    };
    Ok(Some(result))
}
fn main() {
    let cli = Cli::parse();
    let hook = matches!(cli.command, Action::Hook);
    match execute(cli) {
        Ok(Some(v)) => println!("{}", serde_json::to_string_pretty(&v).unwrap()),
        Ok(None) => {}
        Err(e) => {
            if hook {
                eprintln!("Retail Alpha lifecycle integrity check failed")
            } else {
                eprintln!("{}", json!({"error":e.to_string()}))
            }
            std::process::exit(2)
        }
    }
}

#[cfg(test)]
mod evidence_cli_tests {
    use super::*;

    fn parse(extra: &[&str]) -> Result<Cli, clap::Error> {
        let mut args = vec![
            "alpha-lab",
            "workspace",
            "--directory",
            "/unused/workspace",
            "--cwd",
            "/unused/cwd",
        ];
        args.extend_from_slice(extra);
        Cli::try_parse_from(args)
    }

    #[test]
    fn evidence_reader_flag_requires_both_explicit_principals() {
        for args in [
            vec!["--research-evidence-readers"],
            vec![
                "--research-evidence-readers",
                "--research-state",
                "/unused/research",
                "--research-agent-owner",
                "author",
            ],
            vec![
                "--research-evidence-readers",
                "--research-state",
                "/unused/research",
                "--audit-state",
                "/unused/audit",
                "--audit-reviewer",
                "reviewer",
            ],
        ] {
            assert!(parse(&args).is_err());
        }
        let cli = parse(&[
            "--research-evidence-readers",
            "--research-state",
            "/unused/research",
            "--research-agent-owner",
            "author",
            "--audit-state",
            "/unused/audit",
            "--audit-reviewer",
            "reviewer",
        ])
        .unwrap();
        assert!(matches!(
            cli.command,
            Action::Workspace {
                research_evidence_readers: true,
                ..
            }
        ));
    }

    #[test]
    fn existing_workspace_invocations_leave_reader_credentials_disabled() {
        assert!(matches!(
            parse(&[]).unwrap().command,
            Action::Workspace {
                research_evidence_readers: false,
                ..
            }
        ));
        let cli = parse(&[
            "--research-state",
            "/unused/research",
            "--research-agent-owner",
            "author",
        ])
        .unwrap();
        assert!(matches!(
            cli.command,
            Action::Workspace {
                research_evidence_readers: false,
                ..
            }
        ));
    }
}
