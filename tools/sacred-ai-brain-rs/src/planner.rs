use std::collections::{HashMap, HashSet};
use std::time::Instant;

use serde::Serialize;

use crate::guide::{EnemyKind, GuideEntry, ParsedGuide};
use crate::protocol::{EnemyInfo, StateSnapshot};

const BUFF_GRACE_SECS: f64 = 3.0;

const CASTER_KEYWORDS: &[&str] = &[
    "lich",
    "shaman",
    "mage",
    "wizard",
    "sorcer",
    "necromanc",
    "priest",
    "warlock",
    "witch",
    "druid",
    "cleric",
    "magician",
    "illusionist",
];

const RANGED_KEYWORDS: &[&str] = &[
    "archer",
    "bowman",
    "crossbow",
    "ranger",
    "sniper",
    "marksman",
    "hunter",
    "sling",
    "javelin",
    "thrower",
    "sharpshooter",
];

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct EligibleAbility {
    pub id: i64,
    pub name: String,
    pub role: String,
    pub regen_max: f64,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub desc: String,
}

fn match_name(ab_name_lower: &str, pattern_lower: &str) -> bool {
    if ab_name_lower == pattern_lower {
        return true;
    }
    pattern_lower.chars().count() >= 4 && ab_name_lower.contains(pattern_lower)
}

fn find_matching_rule<'a>(
    ab_name_lower: &str,
    entries: &'a [GuideEntry],
) -> Option<(usize, &'a GuideEntry)> {
    entries
        .iter()
        .enumerate()
        .find(|(_, entry)| match_name(ab_name_lower, &entry.name))
}

/// Detect whether ranged or caster enemies are present via `action()` or name keywords.
pub fn detect_enemy_kinds(enemies: &[EnemyInfo]) -> HashSet<EnemyKind> {
    let mut kinds = HashSet::new();
    for enemy in enemies {
        let act = enemy.action.to_uppercase();
        if act == "SHOOT" {
            kinds.insert(EnemyKind::Ranged);
        } else if act == "CAST" {
            kinds.insert(EnemyKind::Caster);
        }
        let name_lower = enemy.name.to_lowercase();
        if CASTER_KEYWORDS.iter().any(|kw| name_lower.contains(kw)) {
            kinds.insert(EnemyKind::Caster);
        }
        if RANGED_KEYWORDS.iter().any(|kw| name_lower.contains(kw)) {
            kinds.insert(EnemyKind::Ranged);
        }
    }
    kinds
}

pub fn hp_percent(state: &StateSnapshot) -> f64 {
    let max_hp = state.hero.max_hp.max(1.0);
    ((state.hero.hp / max_hp) * 1000.0).round() / 10.0
}

/// Filter ready, non-ignored, non-grace abilities against guide conditions without scoring.
pub fn collect_eligible_abilities(
    state: &StateSnapshot,
    guide: &ParsedGuide,
    last_cast: &HashMap<i64, Instant>,
    enemy_kinds: Option<&HashSet<EnemyKind>>,
    now: Instant,
) -> (Vec<EligibleAbility>, HashSet<i64>, Vec<String>) {
    let active_buffs: HashSet<i64> = state.active_buffs.iter().copied().collect();
    let hp_pct = hp_percent(state);
    let enemy_count = state.enemies.len();

    let mut ordered: Vec<(u8, usize, EligibleAbility)> = Vec::new();
    let mut self_cast_ids = HashSet::new();
    let mut buff_debug = Vec::new();

    for ab in &state.abilities {
        let ab_id = ab.id;
        let name_lower = ab.name.trim().to_lowercase();

        if guide.ignore.iter().any(|pat| match_name(&name_lower, pat)) {
            continue;
        }

        let last_ts = last_cast.get(&ab_id).copied();
        let regen_max = ab.regen_max;

        if let Some((idx, rule)) = find_matching_rule(&name_lower, &guide.buffs) {
            let elapsed = last_ts.map(|ts| now.saturating_duration_since(ts).as_secs_f64());
            let in_buff_grace = elapsed.is_some_and(|e| e < BUFF_GRACE_SECS);

            if active_buffs.contains(&ab_id) {
                buff_debug.push(format!("{}({ab_id}):active", ab.name));
                continue;
            }
            if !ab.ready {
                buff_debug.push(format!("{}({ab_id}):not_ready", ab.name));
                continue;
            }
            if let Some(e) = elapsed
                && in_buff_grace
            {
                let rem = BUFF_GRACE_SECS - e;
                buff_debug.push(format!("{}({ab_id}):grace({rem:.1}s)", ab.name));
                continue;
            }
            if let Some(hp_below) = rule.hp_below
                && hp_pct >= hp_below
            {
                buff_debug.push(format!("{}({ab_id}):hp>={hp_below}", ab.name));
                continue;
            }
            if let Some(when_kind) = rule.when
                && !enemy_kinds.is_some_and(|k| k.contains(&when_kind))
            {
                buff_debug.push(format!(
                    "{}({ab_id}):no_{}",
                    ab.name,
                    when_kind.as_str()
                ));
                continue;
            }

            self_cast_ids.insert(ab_id);
            buff_debug.push(format!("{}({ab_id}):READY", ab.name));
            ordered.push((
                0,
                idx,
                EligibleAbility {
                    id: ab_id,
                    name: ab.name.clone(),
                    role: "buff".to_string(),
                    regen_max,
                    desc: rule.desc.clone(),
                },
            ));
        } else {
            let rot_grace = if regen_max > 0.0 {
                (regen_max * 0.70).clamp(0.45, 1.5)
            } else {
                0.6
            };
            let in_rot_grace = last_ts
                .is_some_and(|ts| now.saturating_duration_since(ts).as_secs_f64() < rot_grace);
            if active_buffs.contains(&ab_id) || in_rot_grace || !ab.ready {
                continue;
            }
            let Some((idx, rule)) = find_matching_rule(&name_lower, &guide.rotation) else {
                continue;
            };
            if enemy_count < rule.min_enemies {
                continue;
            }
            if let Some(when_kind) = rule.when
                && !enemy_kinds.is_some_and(|k| k.contains(&when_kind))
            {
                continue;
            }
            if matches!(ab.target_mode, Some(2 | 5)) {
                self_cast_ids.insert(ab_id);
            }
            ordered.push((
                1,
                idx,
                EligibleAbility {
                    id: ab_id,
                    name: ab.name.clone(),
                    role: "combat".to_string(),
                    regen_max,
                    desc: rule.desc.clone(),
                },
            ));
        }
    }

    ordered.sort_by_key(|(group, idx, _)| (*group, *idx));
    let eligible = ordered.into_iter().map(|(_, _, ab)| ab).collect();
    (eligible, self_cast_ids, buff_debug)
}
