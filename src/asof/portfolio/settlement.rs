//! Dated sellability for the synthetic fixed-lot replay.
use super::super::{objects, valid_id, Named, MAX_TIME};
use crate::policy;
use anyhow::{ensure, Context, Result};
use serde::{Deserialize, Serialize};

const MODE: &str = "synthetic_portfolio_sellability";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Calendar {
    schema_version: u8,
    mode: String,
    pub(super) source_id: String,
    universe_id: String,
    #[serde(deserialize_with = "objects")]
    days: Vec<Day>,
    #[serde(deserialize_with = "objects")]
    rules: Vec<Rule>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Day {
    from_utc_s: u64,
    until_utc_s: u64,
    #[serde(deserialize_with = "objects")]
    sessions: Vec<Session>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Session {
    open_utc_s: u64,
    close_utc_s: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Rule {
    effective_from_utc_s: u64,
    effective_until_utc_s: u64,
    sell_lag_trading_days: u8,
}

fn valid_interval(from: u64, until: u64) -> bool {
    from < until && until <= MAX_TIME
}

impl Calendar {
    pub(super) fn read_pinned(bytes: &[u8], digest: &str, universe: &str) -> Result<Self> {
        ensure!(bytes.len() <= 65_536, "settlement document too large");
        ensure!(policy::hash(bytes) == digest, "settlement SHA-256 mismatch");
        let Named(calendar): Named<Self> =
            serde_json::from_slice(bytes).context("invalid settlement document schema")?;
        ensure!(
            calendar.schema_version == 1
                && calendar.mode == MODE
                && valid_id(&calendar.source_id)
                && calendar.universe_id == universe,
            "settlement source, universe, version or mode mismatch"
        );
        ensure!(
            (1..=256).contains(&calendar.days.len()) && (1..=64).contains(&calendar.rules.len()),
            "invalid settlement calendar bounds"
        );
        ensure!(
            calendar
                .days
                .windows(2)
                .all(|pair| pair[0].until_utc_s == pair[1].from_utc_s),
            "settlement calendar days must be contiguous and ordered"
        );
        let days_valid = calendar.days.iter().all(|day| {
            valid_interval(day.from_utc_s, day.until_utc_s)
                && day.sessions.len() <= 8
                && day.sessions.iter().all(|session| {
                    valid_interval(session.open_utc_s, session.close_utc_s)
                        && day.from_utc_s <= session.open_utc_s
                        && session.close_utc_s <= day.until_utc_s
                })
                && day
                    .sessions
                    .windows(2)
                    .all(|pair| pair[0].close_utc_s <= pair[1].open_utc_s)
        });
        ensure!(days_valid, "invalid or overlapping settlement sessions");
        let rules_valid = calendar.rules.iter().all(|rule| {
            valid_interval(rule.effective_from_utc_s, rule.effective_until_utc_s)
                && rule.sell_lag_trading_days <= 1
        }) && calendar
            .rules
            .windows(2)
            .all(|pair| pair[0].effective_until_utc_s <= pair[1].effective_from_utc_s);
        ensure!(rules_valid, "invalid or overlapping settlement rules");
        Ok(calendar)
    }

    pub(super) fn acquisition_at(&self, tick: u64) -> Result<Acquisition, &'static str> {
        let day_index = self
            .days
            .iter()
            .position(|day| (day.from_utc_s..day.until_utc_s).contains(&tick))
            .ok_or("calendar_coverage_missing")?;
        let day = &self.days[day_index];
        if !day
            .sessions
            .iter()
            .any(|session| (session.open_utc_s..session.close_utc_s).contains(&tick))
        {
            return Err("outside_trading_session");
        }
        let rule = self
            .rules
            .iter()
            .find(|rule| (rule.effective_from_utc_s..rule.effective_until_utc_s).contains(&tick))
            .ok_or("settlement_rule_not_effective")?;
        let next_open = self.days[day_index + 1..]
            .iter()
            .find_map(|day| day.sessions.first())
            .map(|session| session.open_utc_s);
        Ok(Acquisition {
            acquired_at_utc_s: tick,
            buy_rule_from_utc_s: rule.effective_from_utc_s,
            buy_rule_until_utc_s: rule.effective_until_utc_s,
            sell_lag_trading_days: rule.sell_lag_trading_days,
            first_sellable_at_utc_s: earliest(rule.sell_lag_trading_days, tick, next_open),
            next_open,
        })
    }
}

#[derive(Clone, Copy, Serialize)]
pub(super) struct Acquisition {
    acquired_at_utc_s: u64,
    buy_rule_from_utc_s: u64,
    buy_rule_until_utc_s: u64,
    sell_lag_trading_days: u8,
    first_sellable_at_utc_s: Option<u64>,
    #[serde(skip)]
    next_open: Option<u64>,
}

fn earliest(lag: u8, tick: u64, next_open: Option<u64>) -> Option<u64> {
    if lag == 0 {
        Some(tick)
    } else {
        next_open
    }
}

#[derive(Serialize)]
pub(super) struct Sellability {
    pub(super) sellable_quantity: u64,
    effective_lag_trading_days: u8,
    first_sellable_at_utc_s: Option<u64>,
    sell_rule_from_utc_s: u64,
    sell_rule_until_utc_s: u64,
    sell_rule_lag_trading_days: u8,
}

impl Acquisition {
    pub(super) fn sellability(self, market: Self, held: u64, tick: u64) -> Sellability {
        let lag = self.sell_lag_trading_days.max(market.sell_lag_trading_days);
        let first = earliest(lag, self.acquired_at_utc_s, self.next_open);
        Sellability {
            sellable_quantity: if first.is_some_and(|minimum| minimum <= tick) {
                held
            } else {
                0
            },
            effective_lag_trading_days: lag,
            first_sellable_at_utc_s: first,
            sell_rule_from_utc_s: market.buy_rule_from_utc_s,
            sell_rule_until_utc_s: market.buy_rule_until_utc_s,
            sell_rule_lag_trading_days: market.sell_lag_trading_days,
        }
    }
}
