use std::collections::{HashMap, HashSet};
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::guide::ParsedGuide;
use crate::planner::{
    EligibleAbility, collect_eligible_abilities, detect_enemy_kinds, hp_percent,
};
use crate::protocol::{ItemInfo, StateSnapshot, TacticalCommand};

const COMBAT_SYSTEM_PROMPT: &str = "\
Autonomous Sacred Gold tactical AI. Return JSON only.\n\
Actions:\n\
- 'cast_ability': MUST be used to trigger ANY skill or buff in 'abilities' (including single-target burst skills like Explosive Charge, AoE skills, and buffs). Requires ability_id from 'abilities'; for role='buff', set target_id=null.\n\
- 'attack': BASIC WEAPON ATTACK ONLY (never uses skills; ability_id MUST be null). Use when 'abilities' is empty, finishing a weak foe, or intentionally saving skills.\n\
- 'kite': Move away when nearest_dist < kite_min_dist and pressured/low HP (ability_id=null, target_id=null).\n\
- 'hold': Deliberately pause (ability_id=null, target_id=null).\n\
Write 'reason' in 2-4 ASCII words (max 24 chars).";

const LOOT_SYSTEM_PROMPT: &str = "\
Autonomous Sacred Gold looting AI. Return JSON only.\n\
Pick 'pickup' ONLY when an item has gold=true, quest=true, potion!=null, category='rune', or quality_rank>=3 (per loot_guide).\n\
If all items have quality_rank<=2 and are not gold/quest/potion/rune, return action='hold', item_id=null.\n\
Write 'reason' in 2-4 ASCII words (max 24 chars).";

fn combat_decision_schema() -> Value {
    json!({
        "type": "object",
        "properties": {
            "action": { "type": "string", "enum": ["cast_ability", "attack", "kite", "hold"] },
            "target_id": { "type": ["integer", "null"] },
            "ability_id": { "type": ["integer", "null"] },
            "reason": { "type": "string", "pattern": "^[A-Za-z0-9 ,.:>+\\-/()!?]{1,24}$" }
        },
        "required": ["action", "target_id", "ability_id", "reason"],
        "additionalProperties": false
    })
}

fn loot_decision_schema() -> Value {
    json!({
        "type": "object",
        "properties": {
            "action": { "type": "string", "enum": ["pickup", "hold"] },
            "item_id": { "type": ["integer", "null"] },
            "reason": { "type": "string", "pattern": "^[A-Za-z0-9 ,.:>+\\-/()!?]{1,24}$" }
        },
        "required": ["action", "item_id", "reason"],
        "additionalProperties": false
    })
}

#[derive(Debug, Default, Deserialize)]
struct RawCombatDecision {
    action: Option<String>,
    target_id: Option<i64>,
    ability_id: Option<i64>,
    reason: Option<String>,
}

#[derive(Debug, Default, Deserialize)]
struct RawLootDecision {
    action: Option<String>,
    item_id: Option<i64>,
    reason: Option<String>,
}

#[derive(Debug, Serialize)]
struct CombatEnemyPrompt<'a> {
    id: i64,
    name: &'a str,
    action: &'a str,
    hp: f64,
    max_hp: f64,
    dist: f64,
}

#[derive(Debug, Serialize)]
struct CombatPrompt<'a> {
    playbook: String,
    hp_pct: f64,
    enemy_count: usize,
    nearest_dist: Option<f64>,
    kite_min_dist: f64,
    abilities: &'a [EligibleAbility],
    enemies: Vec<CombatEnemyPrompt<'a>>,
    active_buffs: &'a [i64],
    recent_actions: &'a [String],
}

#[derive(Debug, Serialize)]
struct LootItemPrompt<'a> {
    id: i64,
    name: &'a str,
    category: &'a str,
    quality: &'a str,
    quality_rank: i64,
    gold: bool,
    quest: bool,
    potion: &'a Option<Value>,
    dist: f64,
}

#[derive(Debug, Serialize)]
struct LootPrompt<'a> {
    loot_guide: String,
    items: Vec<LootItemPrompt<'a>>,
}

#[derive(Debug, Clone)]
pub struct OllamaClient {
    http: reqwest::Client,
    url: String,
    model: String,
}

impl OllamaClient {
    pub fn new(url: impl Into<String>, model: impl Into<String>) -> Result<Self> {
        let http = reqwest::Client::builder()
            .pool_max_idle_per_host(2)
            .build()
            .context("build reqwest client")?;
        Ok(Self {
            http,
            url: url.into(),
            model: model.into(),
        })
    }

    pub async fn warmup(&self) {
        println!("[sacred-ai-brain] Warming up {} ...", self.model);
        let t0 = Instant::now();
        let req_body = json!({
            "model": self.model,
            "stream": false,
            "keep_alive": "10m",
            "format": "json",
            "options": { "num_predict": 1, "num_ctx": 1280 },
            "messages": [{ "role": "user", "content": "{}" }]
        });

        let res = self
            .http
            .post(&self.url)
            .timeout(Duration::from_secs(60))
            .json(&req_body)
            .send()
            .await;

        match res {
            Ok(resp) => match resp.error_for_status() {
                Ok(ok_resp) => {
                    let _ = ok_resp.bytes().await;
                    println!(
                        "[sacred-ai-brain] Model ready ({:.1}s).",
                        t0.elapsed().as_secs_f64()
                    );
                }
                Err(err) => {
                    eprintln!("[sacred-ai-brain] Warmup failed: {err}");
                }
            },
            Err(err) => {
                eprintln!("[sacred-ai-brain] Warmup failed: {err}");
            }
        }
    }

    async fn call_chat(&self, system_prompt: &str, user_content: String, schema: Value) -> Result<String> {
        let req_body = json!({
            "model": self.model,
            "stream": false,
            "keep_alive": "10m",
            "format": schema,
            "options": { "temperature": 0.1, "num_predict": 64, "num_ctx": 1280 },
            "messages": [
                { "role": "system", "content": system_prompt },
                { "role": "user", "content": user_content }
            ]
        });

        let resp = self
            .http
            .post(&self.url)
            .timeout(Duration::from_secs(15))
            .json(&req_body)
            .send()
            .await
            .context("ollama http post")?
            .error_for_status()
            .context("ollama http status")?;

        let raw: Value = resp.json().await.context("parse ollama response json")?;
        let content = raw
            .get("message")
            .and_then(|m| m.get("content"))
            .and_then(|c| c.as_str())
            .unwrap_or("{}")
            .to_string();
        Ok(content)
    }

    pub async fn query_combat(
        &self,
        state: &StateSnapshot,
        guide: &ParsedGuide,
        last_cast: &HashMap<i64, Instant>,
        recent_actions: &[String],
        now: Instant,
    ) -> Result<(TacticalCommand, String)> {
        let enemy_kinds = detect_enemy_kinds(&state.enemies);
        let (eligible, self_cast_ids, buff_debug) =
            collect_eligible_abilities(state, guide, last_cast, Some(&enemy_kinds), now);

        let prompt_abilities: Vec<EligibleAbility> = eligible.iter().take(6).cloned().collect();
        let prompt_enemies: Vec<CombatEnemyPrompt<'_>> = state
            .enemies
            .iter()
            .take(4)
            .map(|e| CombatEnemyPrompt {
                id: e.id,
                name: &e.name,
                action: &e.action,
                hp: e.hp,
                max_hp: e.max_hp,
                dist: e.dist,
            })
            .collect();

        let prompt = CombatPrompt {
            playbook: guide.playbook.chars().take(200).collect(),
            hp_pct: hp_percent(state),
            enemy_count: state.enemies.len(),
            nearest_dist: state.enemies.first().map(|e| e.dist),
            kite_min_dist: guide.kite.min_dist,
            abilities: &prompt_abilities,
            enemies: prompt_enemies,
            active_buffs: &state.active_buffs,
            recent_actions,
        };

        let user_content = serde_json::to_string(&prompt).context("serialize combat prompt")?;
        let content = self
            .call_chat(COMBAT_SYSTEM_PROMPT, user_content, combat_decision_schema())
            .await?;

        Ok(build_combat_command_from_content(
            &content,
            state,
            &prompt_abilities,
            &self_cast_ids,
            &buff_debug,
        ))
    }

    pub async fn query_loot(
        &self,
        state: &StateSnapshot,
        guide: &ParsedGuide,
    ) -> Result<(TacticalCommand, String)> {
        let loot_guide: String = if guide.loot.trim().is_empty() {
            guide.playbook.chars().take(200).collect()
        } else {
            guide.loot.chars().take(200).collect()
        };

        let prompt_items: Vec<LootItemPrompt<'_>> = state
            .items
            .iter()
            .take(8)
            .map(|it| LootItemPrompt {
                id: it.id,
                name: &it.name,
                category: &it.category,
                quality: &it.quality,
                quality_rank: it.quality_rank,
                gold: it.gold,
                quest: it.quest,
                potion: &it.potion,
                dist: it.dist,
            })
            .collect();

        let prompt = LootPrompt {
            loot_guide,
            items: prompt_items,
        };
        let user_content = serde_json::to_string(&prompt).context("serialize loot prompt")?;
        let content = self
            .call_chat(LOOT_SYSTEM_PROMPT, user_content, loot_decision_schema())
            .await?;

        Ok(build_loot_command_from_content(&content, state))
    }
}

/// Validate LLM combat output without overriding valid AI choices (`force-buff`/`force-skill` removed).
pub fn build_combat_command_from_content(
    content: &str,
    state: &StateSnapshot,
    eligible_abilities: &[EligibleAbility],
    self_cast_ids: &HashSet<i64>,
    buff_debug: &[String],
) -> (TacticalCommand, String) {
    let (decision, llm_ok) = match serde_json::from_str::<RawCombatDecision>(content) {
        Ok(d) => (d, true),
        Err(_) => (RawCombatDecision::default(), false),
    };

    let eligible_ids: HashSet<i64> = eligible_abilities.iter().map(|a| a.id).collect();
    let enemy_ids: HashSet<i64> = state.enemies.iter().map(|e| e.id).collect();
    let fallback_target = state.enemies.first().map(|e| e.id);

    let mut action = if llm_ok {
        decision.action.unwrap_or_else(|| "hold".to_string())
    } else {
        "hold".to_string()
    };
    let mut target_id = decision.target_id;
    let mut ability_id = decision.ability_id;
    let mut reason: String = decision
        .reason
        .unwrap_or_default()
        .chars()
        .take(24)
        .collect();
    let mut self_cast = false;

    if !llm_ok {
        action = "hold".to_string();
        target_id = None;
        ability_id = None;
        if reason.is_empty() {
            reason = "llm-parse-fallback".to_string();
        }
    } else {
        match action.as_str() {
            "cast_ability" => {
                if ability_id.is_none_or(|id| !eligible_ids.contains(&id)) {
                    action = "hold".to_string();
                    ability_id = None;
                    target_id = None;
                    reason = "invalid-ability".to_string();
                } else {
                    self_cast = ability_id.is_some_and(|id| self_cast_ids.contains(&id));
                    if self_cast {
                        target_id = None;
                    } else {
                        if target_id.is_none_or(|id| !enemy_ids.contains(&id)) {
                            target_id = fallback_target;
                        }
                        if target_id.is_none() {
                            action = "hold".to_string();
                            ability_id = None;
                        }
                    }
                }
            }
            "attack" => {
                ability_id = None;
                self_cast = false;
                if target_id.is_none_or(|id| !enemy_ids.contains(&id)) {
                    target_id = fallback_target;
                }
                if target_id.is_none() {
                    action = "hold".to_string();
                }
            }
            "kite" | "hold" => {
                ability_id = None;
                target_id = None;
                self_cast = false;
            }
            _ => {
                action = "hold".to_string();
                ability_id = None;
                target_id = None;
                self_cast = false;
            }
        }
    }

    if reason.is_empty() {
        reason = match action.as_str() {
            "cast_ability" => format!("cast {}", ability_id.unwrap_or_default()),
            "attack" => format!("attack -> {}", target_id.unwrap_or_default()),
            other => other.to_string(),
        }
        .chars()
        .take(24)
        .collect();
    }

    let ttl = match action.as_str() {
        "attack" => 4.5,
        "cast_ability" if self_cast => 2.8,
        "cast_ability" => 2.5,
        "kite" => 2.0,
        _ => 1.2,
    };

    let buffs_str = if buff_debug.is_empty() {
        "none".to_string()
    } else {
        buff_debug.join(", ")
    };
    let mut active_list = state.active_buffs.clone();
    active_list.sort_unstable();

    let debug_info = format!(
        "ab={}/{} en={} active={:?} buffs=[{}]",
        eligible_abilities.len(),
        state.abilities.len(),
        state.enemies.len(),
        active_list,
        buffs_str
    );

    let cmd = TacticalCommand {
        msg_type: "command".to_string(),
        seq: state.seq,
        ttl,
        action,
        target_id,
        ability_id,
        item_id: None,
        self_cast,
        reason,
    };

    (cmd, debug_info)
}

/// Validate LLM loot output (`pickup` with valid `item_id`, else `hold`).
pub fn build_loot_command_from_content(
    content: &str,
    state: &StateSnapshot,
) -> (TacticalCommand, String) {
    let (decision, llm_ok) = match serde_json::from_str::<RawLootDecision>(content) {
        Ok(d) => (d, true),
        Err(_) => (RawLootDecision::default(), false),
    };

    let items_by_id: HashMap<i64, &ItemInfo> = state.items.iter().map(|it| (it.id, it)).collect();
    let mut reason: String = decision
        .reason
        .unwrap_or_default()
        .chars()
        .take(24)
        .collect();

    if llm_ok
        && decision.action.as_deref() == Some("pickup")
        && let Some(item_id) = decision.item_id
        && let Some(item) = items_by_id.get(&item_id)
    {
        if reason.is_empty() {
            reason = format!("Loot {}: {}", item.quality, item.name)
                .chars()
                .take(24)
                .collect();
        }
        let cmd = TacticalCommand {
            msg_type: "command".to_string(),
            seq: state.seq,
            ttl: 2.0,
            action: "pickup".to_string(),
            target_id: None,
            ability_id: None,
            item_id: Some(item_id),
            self_cast: false,
            reason,
        };
        let debug = format!("items={} pick={} ({})", state.items.len(), item_id, item.name);
        return (cmd, debug);
    }

    if !llm_ok && reason.is_empty() {
        reason = "loot-parse-fallback".to_string();
    } else if reason.is_empty() {
        reason = format!("Skip {} item(s)", state.items.len())
            .chars()
            .take(24)
            .collect();
    }

    let cmd = TacticalCommand::hold(state.seq, 1.5, reason);
    let debug = format!("items={} skip", state.items.len());
    (cmd, debug)
}
