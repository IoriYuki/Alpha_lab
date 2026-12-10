//! Build one historical cross-section from the decision roster and evaluate its Qlib IC.
use super::{
    binary64, column, universe::Roster, valid_id, validate_numeric_encoding, Named,
    SelectedObservation, Snapshot, MAX_TIME,
};
use crate::{policy, qlib_ic, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

const INDEX_FIELD: &str = "total_return_index";

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Query {
    schema_version: u8,
    mode: String,
    pub(super) universe_id: String,
    pub(super) roster_source_id: String,
    pub(super) roster_sha256: String,
    pub(super) score_source_id: String,
    pub(super) score_snapshot_sha256: String,
    price_source_id: String,
    pub(super) price_snapshot_sha256: String,
    pub(super) score_field: String,
    pub(super) score_period_end_utc_s: u64,
    pub(super) decision_utc_s: u64,
    label_end_utc_s: u64,
    evaluation_utc_s: u64,
}

impl Query {
    pub(super) fn validate(&self) -> Result<()> {
        ensure!(
            self.schema_version == 1 && self.mode == "synthetic_pit_ic",
            "invalid PIT IC schema version or mode"
        );
        ensure!(
            [
                &self.universe_id,
                &self.roster_source_id,
                &self.score_source_id,
                &self.price_source_id,
                &self.score_field
            ]
            .into_iter()
            .all(|id| valid_id(id)),
            "invalid PIT IC identifier"
        );
        ensure!(
            self.score_period_end_utc_s <= self.decision_utc_s
                && self.decision_utc_s < self.label_end_utc_s
                && self.label_end_utc_s <= self.evaluation_utc_s
                && self.evaluation_utc_s <= MAX_TIME,
            "invalid decision or return interval"
        );
        Ok(())
    }
}

fn observation(
    q: &Query,
    score: &SelectedObservation,
    entry: &SelectedObservation,
    exit: &SelectedObservation,
) -> std::result::Result<Value, Value> {
    let instrument = &score.key.instrument;
    let problem =
        |stage: &str, reason: &str| json!({"stage":stage,"reason":reason,"instrument":instrument});
    let value = binary64(&score.value).ok_or_else(|| problem("score", "unrepresentable_score"))?;
    let start = binary64(&entry.value)
        .filter(|v| *v > 0.0)
        .ok_or_else(|| problem("return", "invalid_entry_index"))?;
    let end = binary64(&exit.value)
        .filter(|v| *v >= 0.0)
        .ok_or_else(|| problem("return", "invalid_exit_index"))?;
    let change = (end - start) / start;
    if !change.is_finite() || change < -1.0 || (end > 0.0 && change == -1.0) {
        return Err(problem("return", "unrepresentable_return"));
    }
    Ok(
        json!({"instrument":instrument, "decision_utc_s":q.decision_utc_s,
        "score":value, "score_available_utc_s":score.published_at_utc_s.max(score.received_at_utc_s),
        "label_end_utc_s":q.label_end_utc_s, "forward_return":change}),
    )
}

pub fn evaluate(
    query_bytes: &[u8],
    roster_bytes: &[u8],
    score_bytes: &[u8],
    price_bytes: &[u8],
) -> Result<Value> {
    ensure!(query_bytes.len() <= 65_536, "PIT IC query too large");
    let Named(q): Named<Query> =
        serde_json::from_slice(query_bytes).context("invalid PIT IC query schema")?;
    q.validate()?;
    let roster = Roster::read_pinned(
        roster_bytes,
        &q.roster_sha256,
        &q.roster_source_id,
        &q.universe_id,
    )?;
    let scores = Snapshot::read_pinned(score_bytes, &q.score_snapshot_sha256, &q.score_source_id)?;
    let prices = Snapshot::read_pinned(price_bytes, &q.price_snapshot_sha256, &q.price_source_id)?;
    validate_numeric_encoding(score_bytes).map_err(|e| anyhow::anyhow!("score snapshot: {e}"))?;
    validate_numeric_encoding(price_bytes).map_err(|e| anyhow::anyhow!("price snapshot: {e}"))?;
    let mut receipt = json!({"schema_version":1, "scope":"synthetic_pit_ic", "policy_version":"pit-ic-total-return-index-v1",
        "provenance":PROVENANCE, "synthetic_only":true, "research_validated":false, "deployment_permitted":false,
        "query_sha256":policy::hash(query_bytes), "bindings":q, "selection_sha256":{},
        "status":"blocked", "block":null, "member_count":null, "worker_input":null, "calculation":null});
    let members = &roster.members;
    let availability = roster.availability(q.decision_utc_s);
    if availability != "eligible" {
        receipt["block"] = json!({"stage":"roster","reason":availability});
        return Ok(receipt);
    }
    receipt["member_count"] = json!(members.len());
    if members.len() > qlib_ic::MAX_OBSERVATIONS {
        receipt["block"] = json!({"stage":"worker_input","reason":"worker_row_limit"});
        return Ok(receipt);
    }

    // All three columns are requested for precisely the initial roster, in the same order.
    let score = column(
        members,
        &q.score_field,
        q.score_period_end_utc_s,
        q.decision_utc_s,
        &scores,
    )?;
    let entry = column(
        members,
        INDEX_FIELD,
        q.decision_utc_s,
        q.decision_utc_s,
        &prices,
    )?;
    let exit = column(
        members,
        INDEX_FIELD,
        q.label_end_utc_s,
        q.evaluation_utc_s,
        &prices,
    )?;
    for (stage, selection) in [("score", &score), ("entry", &entry), ("exit", &exit)] {
        if selection.panel.is_none() {
            let cells: Vec<_> = selection
                .decisions
                .iter()
                .filter(|d| d["reason"] != "selected")
                .collect();
            receipt["block"] = json!({"stage":stage,"reason":"incomplete_panel","cells":cells});
            return Ok(receipt);
        }
        receipt["selection_sha256"][stage] = json!(selection.panel_sha256);
    }
    let (Some(scores), Some(entries), Some(exits)) = (score.panel, entry.panel, exit.panel) else {
        anyhow::bail!("inconsistent PIT selection");
    };
    ensure!(
        scores.len() == members.len()
            && entries.len() == members.len()
            && exits.len() == members.len(),
        "inconsistent PIT coverage"
    );
    let mut observations = Vec::with_capacity(members.len());
    for (((member, score), entry), exit) in members.iter().zip(&scores).zip(&entries).zip(&exits) {
        ensure!(
            member == &score.key.instrument
                && member == &entry.key.instrument
                && member == &exit.key.instrument,
            "inconsistent PIT alignment"
        );
        match observation(&q, score, entry, exit) {
            Ok(row) => observations.push(row),
            Err(block) => {
                receipt["block"] = block;
                return Ok(receipt);
            }
        }
    }
    let input = json!({"schema_version":1,"mode":"synthetic_qlib_ic","observations":observations});
    let bytes = serde_json::to_vec(&input)?;
    if bytes.len() > qlib_ic::MAX_INPUT_BYTES {
        receipt["block"] = json!({"stage":"worker_input","reason":"worker_byte_limit"});
        return Ok(receipt);
    }
    receipt["calculation"] = qlib_ic::evaluate(&bytes)?;
    receipt["worker_input"] = input;
    receipt["status"] = json!("computed");
    Ok(receipt)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn original_index_tokens_distinguish_zero_and_underflow() {
        for token in [
            "0",
            "-0.0",
            "0.0e-1000",
            "null",
            "1e-30",
            "18446744073709551615",
        ] {
            let snapshot = format!(r#"{{"records":[{{"value":{token}}}]}}"#);
            validate_numeric_encoding(snapshot.as_bytes()).unwrap();
        }
        for token in ["1e-1000", "-2.5e-9999", "18446744073709551617"] {
            let snapshot = format!(r#"{{"records":[{{"value":{token}}}]}}"#);
            assert!(validate_numeric_encoding(snapshot.as_bytes()).is_err());
        }
    }
}
