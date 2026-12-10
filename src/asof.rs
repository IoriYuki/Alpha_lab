//! Point-in-time selection for a single, digest-bound synthetic source.
pub mod cost_replay;
mod execution;
pub mod panel_clocks;
pub mod pit_ic;
pub mod portfolio;
pub mod source_admission;
pub mod universe;

use crate::{policy, PROVENANCE};
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{json, value::RawValue, Number, Value};
use std::collections::BTreeMap;
use std::{fmt, marker::PhantomData};

const MAX_TIME: u64 = 253_402_300_799; // Last whole UTC second of year 9999.
const MODE: &str = "synthetic_asof";

// Serde also accepts positional arrays for derived structs. Here field names
// identify the publication and receipt clocks, so require named JSON objects.
fn object<'de, D: serde::Deserializer<'de>, T: Deserialize<'de>>(d: D) -> Result<T, D::Error> {
    struct Object<T>(PhantomData<T>);
    impl<'de, T: Deserialize<'de>> serde::de::Visitor<'de> for Object<T> {
        type Value = T;
        fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
            f.write_str("a JSON object with named fields")
        }
        fn visit_map<M: serde::de::MapAccess<'de>>(self, map: M) -> Result<T, M::Error> {
            T::deserialize(serde::de::value::MapAccessDeserializer::new(map))
        }
    }
    d.deserialize_map(Object(PhantomData))
}

#[derive(Deserialize)]
#[serde(transparent, bound(deserialize = "T: Deserialize<'de>"))]
struct Named<T>(#[serde(deserialize_with = "object")] T);

fn objects<'de, D: serde::Deserializer<'de>, T: Deserialize<'de>>(
    d: D,
) -> Result<Vec<T>, D::Error> {
    Ok(Vec::<Named<T>>::deserialize(d)?
        .into_iter()
        .map(|row| row.0)
        .collect())
}

#[derive(Clone, Debug, Deserialize, Serialize, PartialEq, Eq, PartialOrd, Ord)]
#[serde(deny_unknown_fields)]
struct ObservationKey {
    instrument: String,
    field: String,
    period_end_utc_s: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Query {
    schema_version: u8,
    mode: String,
    source_id: String,
    snapshot_sha256: String,
    cutoff_utc_s: u64,
    #[serde(deserialize_with = "objects")]
    required: Vec<ObservationKey>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Snapshot {
    schema_version: u8,
    mode: String,
    source_id: String,
    #[serde(deserialize_with = "objects")]
    records: Vec<Record>,
}

#[derive(Deserialize, PartialEq, Eq)]
#[serde(try_from = "String")]
enum State {
    Value,
    Withdrawn,
}

impl TryFrom<String> for State {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        match value.as_str() {
            "value" => Ok(Self::Value),
            "withdrawn" => Ok(Self::Withdrawn),
            _ => Err("expected value or withdrawn"),
        }
    }
}

#[derive(Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
struct Record {
    #[serde(deserialize_with = "object")]
    key: ObservationKey,
    revision: u32,
    // Require explicit nulls. Accidentally omitted fields are schema errors.
    #[serde(deserialize_with = "Option::deserialize")]
    published_at_utc_s: Option<u64>,
    #[serde(deserialize_with = "Option::deserialize")]
    received_at_utc_s: Option<u64>,
    state: State,
    #[serde(deserialize_with = "Option::deserialize")]
    value: Option<Number>,
}

fn valid_id(s: &str) -> bool {
    (1..=128).contains(&s.len())
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._:-".contains(&b))
}

impl ObservationKey {
    fn validate(&self) -> Result<()> {
        ensure!(
            valid_id(&self.instrument) && valid_id(&self.field),
            "invalid observation identifier"
        );
        ensure!(self.period_end_utc_s <= MAX_TIME, "invalid period end");
        Ok(())
    }
}

impl Record {
    fn validate(&self) -> Result<()> {
        self.key.validate()?;
        ensure!(self.revision > 0, "revision must be positive");
        ensure!(
            (self.state == State::Value) == self.value.is_some(),
            "value needs a number; withdrawal needs null"
        );
        for time in [self.published_at_utc_s, self.received_at_utc_s]
            .into_iter()
            .flatten()
        {
            ensure!(
                (self.key.period_end_utc_s..=MAX_TIME).contains(&time),
                "clock outside realized observation range"
            );
        }
        Ok(())
    }
}

// A dated release received late becomes usable only when *both* clocks permit it.
// Lower revisions never resurrect a withdrawn or ambiguous higher revision.
fn select<'a>(records: &[&'a Record], cutoff: u64) -> (&'static str, Option<&'a Record>) {
    let mut highest: Option<&Record> = None;
    let mut conflicting = false;
    let mut unknown_revision = 0;
    for &r in records {
        let clocks = [r.published_at_utc_s, r.received_at_utc_s];
        if clocks.iter().flatten().any(|&time| time > cutoff) {
            continue;
        }
        if clocks.contains(&None) {
            unknown_revision = unknown_revision.max(r.revision);
            continue;
        }
        match highest {
            Some(h) if h.revision > r.revision => {}
            Some(h) if h.revision == r.revision => {
                conflicting |= h != r;
            }
            _ => {
                highest = Some(r);
                conflicting = false;
            }
        }
    }
    if unknown_revision > 0 && unknown_revision >= highest.map_or(0, |r| r.revision) {
        return ("unknown_clock", None);
    }
    match highest {
        None => ("no_visible_revision", None),
        Some(_) if conflicting => ("conflicting_revision", None),
        Some(r) if r.state == State::Withdrawn => ("withdrawn", None),
        Some(r) => ("selected", Some(r)),
    }
}

impl Snapshot {
    fn read_pinned(bytes: &[u8], expected_hash: &str, source: &str) -> Result<Self> {
        ensure!(bytes.len() <= 2_000_000, "snapshot too large");
        ensure!(
            expected_hash == policy::hash(bytes),
            "snapshot SHA-256 mismatch"
        );
        let Named(snapshot): Named<Self> =
            serde_json::from_slice(bytes).context("invalid as-of snapshot schema")?;
        ensure!(
            snapshot.schema_version == 1 && snapshot.mode == MODE && snapshot.source_id == source,
            "snapshot source, version or mode mismatch"
        );
        for row in &snapshot.records {
            row.validate()?;
        }
        Ok(snapshot)
    }
}

#[derive(Serialize)]
struct SelectedObservation {
    key: ObservationKey,
    revision: u32,
    value: Number,
    published_at_utc_s: u64,
    received_at_utc_s: u64,
}

#[derive(Serialize)]
struct Panel {
    status: &'static str,
    required_count: Option<usize>,
    selected_count: Option<usize>,
    decisions: Vec<Value>,
    panel: Option<Vec<SelectedObservation>>,
    panel_sha256: Option<String>,
}

impl Panel {
    fn unavailable_universe() -> Self {
        Self {
            status: "blocked",
            required_count: None,
            selected_count: None,
            decisions: vec![],
            panel: None,
            panel_sha256: None,
        }
    }

    fn receipt(self, metadata: Value) -> Result<Value> {
        #[derive(Serialize)]
        struct Receipt {
            #[serde(flatten)]
            metadata: Value,
            #[serde(flatten)]
            selection: Panel,
            schema_version: u8,
            provenance: &'static str,
            validated: bool,
            deployment_permitted: bool,
        }
        Ok(serde_json::to_value(Receipt {
            metadata,
            selection: self,
            schema_version: 1,
            provenance: PROVENANCE,
            validated: false,
            deployment_permitted: false,
        })?)
    }
}

fn select_panel(required: &[ObservationKey], cutoff: u64, snapshot: &Snapshot) -> Result<Panel> {
    let mut by_key = BTreeMap::new();
    for key in required {
        key.validate()?;
        ensure!(
            key.period_end_utc_s <= cutoff,
            "required observation ends after cutoff"
        );
        ensure!(
            by_key.insert(key, Vec::new()).is_none(),
            "duplicate required observation"
        );
    }
    for r in &snapshot.records {
        if let Some(records) = by_key.get_mut(&r.key) {
            records.push(r);
        }
    }

    let mut decisions = Vec::with_capacity(required.len());
    let mut rows = Vec::with_capacity(required.len());
    for key in required {
        let (reason, selected) = select(&by_key[key], cutoff);
        decisions.push(json!({"key":key, "reason":reason}));
        if let Some(r) = selected {
            rows.push(SelectedObservation {
                key: key.clone(),
                revision: r.revision,
                value: r
                    .value
                    .clone()
                    .context("selected observation has no value")?,
                published_at_utc_s: r
                    .published_at_utc_s
                    .context("selected observation has no publication clock")?,
                received_at_utc_s: r
                    .received_at_utc_s
                    .context("selected observation has no receipt clock")?,
            });
        }
    }
    let selected_count = rows.len();
    let ready = selected_count == required.len();
    let panel = ready.then_some(rows);
    let panel_sha256 = match &panel {
        Some(rows) => Some(policy::digest(&serde_json::to_value(rows)?)),
        None => None,
    };
    Ok(Panel {
        status: if ready { "ready" } else { "blocked" },
        required_count: Some(required.len()),
        selected_count: Some(selected_count),
        decisions,
        panel_sha256,
        panel,
    })
}

// Inspect the original value tokens before a nonzero index such as 1e-1000
// can be indistinguishable from a terminal zero. This applies to the numerical worker
// input contracts. The existing as-of routes keep their number representation.
fn validate_numeric_encoding(snapshot_bytes: &[u8]) -> Result<()> {
    #[derive(Deserialize)]
    struct Source<'a> {
        #[serde(borrow)]
        records: Vec<Cell<'a>>,
    }
    #[derive(Deserialize)]
    struct Cell<'a> {
        #[serde(borrow)]
        value: &'a RawValue,
    }
    let source: Source = serde_json::from_slice(snapshot_bytes)?;
    for cell in source.records {
        let token = cell.value.get();
        if token == "null" {
            continue;
        }
        let number: Number = serde_json::from_str(token)?;
        if !token.contains(['.', 'e', 'E']) {
            ensure!(
                number.is_i64() || number.is_u64(),
                "integer literal outside supported input range"
            );
        }
        if number.as_f64() == Some(0.0) {
            let mantissa = token.split(['e', 'E']).next().unwrap_or(token);
            ensure!(
                !mantissa.bytes().any(|c| matches!(c, b'1'..=b'9')),
                "nonzero input underflows binary64"
            );
        }
    }
    Ok(())
}

fn column(
    members: &[String],
    field: &str,
    period_end: u64,
    cutoff: u64,
    snapshot: &Snapshot,
) -> Result<Panel> {
    let required = members
        .iter()
        .map(|instrument| ObservationKey {
            instrument: instrument.clone(),
            field: field.to_owned(),
            period_end_utc_s: period_end,
        })
        .collect::<Vec<_>>();
    select_panel(&required, cutoff, snapshot)
}

// Both Rust's label computation and the pinned Qlib worker use binary64. Reject an
// integer which would silently change before it reaches either calculation.
fn binary64(number: &Number) -> Option<f64> {
    let x = number.as_f64()?;
    if !x.is_finite()
        || number.as_i64().is_some_and(|i| i as i128 != x as i128)
        || number.as_u64().is_some_and(|u| u as i128 != x as i128)
    {
        return None;
    }
    Some(x)
}

pub fn evaluate(query_bytes: &[u8], snapshot_bytes: &[u8]) -> Result<Value> {
    ensure!(query_bytes.len() <= 65_536, "as-of input too large");
    let Named(q): Named<Query> =
        serde_json::from_slice(query_bytes).context("invalid as-of query schema")?;
    ensure!(
        q.schema_version == 1 && q.mode == MODE && valid_id(&q.source_id),
        "invalid query version, mode or source"
    );
    ensure!(q.cutoff_utc_s <= MAX_TIME, "invalid cutoff");
    ensure!(
        (1..=512).contains(&q.required.len()),
        "expected 1 to 512 required observations"
    );
    let snapshot = Snapshot::read_pinned(snapshot_bytes, &q.snapshot_sha256, &q.source_id)?;
    select_panel(&q.required, q.cutoff_utc_s, &snapshot)?.receipt(json!({
        "policy_version":"synthetic-asof-v1", "scope":MODE,
        "source_id":q.source_id, "cutoff_utc_s":q.cutoff_utc_s,
        "query_sha256":policy::hash(query_bytes), "snapshot_sha256":q.snapshot_sha256,
    }))
}
