//! Synthetic historical membership and observation selection.
use super::{objects, select_panel, valid_id, Named, ObservationKey, Panel, Snapshot, MAX_TIME};
use crate::policy;
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeSet;

const MODE: &str = "synthetic_universe_asof";
const ROSTER_MODE: &str = "synthetic_full_roster";
const MAX_MEMBERS: usize = 4096;
const MAX_OBSERVATIONS: usize = 32;
const MAX_PANEL_ROWS: usize = 8192;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Query {
    schema_version: u8,
    mode: String,
    source_id: String,
    snapshot_sha256: String,
    universe_id: String,
    roster_source_id: String,
    roster_sha256: String,
    cutoff_utc_s: u64,
    #[serde(deserialize_with = "objects")]
    observations: Vec<Observation>,
}

#[derive(Deserialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(deny_unknown_fields)]
struct Observation {
    field: String,
    period_end_utc_s: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Roster {
    schema_version: u8,
    mode: String,
    source_id: String,
    universe_id: String,
    effective_from_utc_s: u64,
    effective_until_utc_s: u64,
    #[serde(deserialize_with = "Option::deserialize")]
    published_at_utc_s: Option<u64>,
    #[serde(deserialize_with = "Option::deserialize")]
    received_at_utc_s: Option<u64>,
    pub(super) members: Vec<String>,
}

impl Query {
    fn validate(&self) -> Result<()> {
        ensure!(
            self.schema_version == 1
                && self.mode == MODE
                && valid_id(&self.source_id)
                && valid_id(&self.roster_source_id)
                && valid_id(&self.universe_id),
            "invalid universe query version, mode or identifier"
        );
        ensure!(self.cutoff_utc_s <= MAX_TIME, "invalid cutoff");
        ensure!(
            (1..=MAX_OBSERVATIONS).contains(&self.observations.len()),
            "invalid observation count"
        );
        let mut unique = BTreeSet::new();
        for observation in &self.observations {
            ensure!(
                valid_id(&observation.field) && observation.period_end_utc_s <= self.cutoff_utc_s,
                "invalid universe observation"
            );
            ensure!(unique.insert(observation), "duplicate universe observation");
        }
        Ok(())
    }
}

impl Roster {
    pub(super) fn read_pinned(
        bytes: &[u8],
        expected_digest: &str,
        roster_source_id: &str,
        universe_id: &str,
    ) -> Result<Self> {
        ensure!(bytes.len() <= 2_000_000, "roster too large");
        ensure!(
            expected_digest == policy::hash(bytes),
            "roster SHA-256 mismatch"
        );
        let Named(mut roster): Named<Self> =
            serde_json::from_slice(bytes).context("invalid universe roster schema")?;
        ensure!(
            roster.schema_version == 1
                && roster.mode == ROSTER_MODE
                && roster.source_id == roster_source_id
                && roster.universe_id == universe_id,
            "roster source, universe, version or mode mismatch"
        );
        ensure!(
            roster.effective_from_utc_s < roster.effective_until_utc_s
                && roster.effective_until_utc_s <= MAX_TIME,
            "invalid roster effective interval"
        );
        ensure!(
            [roster.published_at_utc_s, roster.received_at_utc_s]
                .into_iter()
                .flatten()
                .all(|time| time <= MAX_TIME),
            "invalid roster clock"
        );
        ensure!(
            (1..=MAX_MEMBERS).contains(&roster.members.len()),
            "invalid roster member count"
        );
        roster.members.sort_unstable();
        ensure!(
            roster.members.iter().all(|member| valid_id(member))
                && roster.members.windows(2).all(|pair| pair[0] != pair[1]),
            "invalid or duplicate roster member"
        );
        Ok(roster)
    }

    pub(super) fn availability(&self, cutoff: u64) -> &'static str {
        if !(self.effective_from_utc_s..self.effective_until_utc_s).contains(&cutoff) {
            return "outside_effective_window";
        }
        let clocks = [self.published_at_utc_s, self.received_at_utc_s];
        if clocks.into_iter().flatten().any(|time| time > cutoff) {
            return "not_yet_available";
        }
        if clocks.contains(&None) {
            return "unknown_clock";
        }
        "eligible"
    }
}

pub fn evaluate(query_bytes: &[u8], roster_bytes: &[u8], snapshot_bytes: &[u8]) -> Result<Value> {
    ensure!(
        query_bytes.len() <= 65_536,
        "universe as-of query too large"
    );
    let Named(query): Named<Query> =
        serde_json::from_slice(query_bytes).context("invalid universe as-of query schema")?;
    query.validate()?;
    let roster = Roster::read_pinned(
        roster_bytes,
        &query.roster_sha256,
        &query.roster_source_id,
        &query.universe_id,
    )?;
    let snapshot = Snapshot::read_pinned(snapshot_bytes, &query.snapshot_sha256, &query.source_id)?;
    let required_count = roster.members.len() * query.observations.len();
    ensure!(
        required_count <= MAX_PANEL_ROWS,
        "too many required universe observations"
    );
    let availability = roster.availability(query.cutoff_utc_s);
    let (member_count, panel) = if availability == "eligible" {
        let mut required = Vec::with_capacity(required_count);
        for member in &roster.members {
            for observation in &query.observations {
                required.push(ObservationKey {
                    instrument: member.clone(),
                    field: observation.field.clone(),
                    period_end_utc_s: observation.period_end_utc_s,
                });
            }
        }
        (
            Some(roster.members.len()),
            select_panel(&required, query.cutoff_utc_s, &snapshot)?,
        )
    } else {
        (None, Panel::unavailable_universe())
    };
    panel.receipt(json!({
        "policy_version":"synthetic-universe-asof-v1", "scope":MODE,
        "source_id":query.source_id, "snapshot_sha256":query.snapshot_sha256,
        "universe_id":query.universe_id, "roster_source_id":query.roster_source_id,
        "roster_sha256":query.roster_sha256, "cutoff_utc_s":query.cutoff_utc_s,
        "query_sha256":policy::hash(query_bytes), "roster_status":availability,
        "member_count":member_count,
    }))
}
