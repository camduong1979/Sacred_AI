use serde::{Deserialize, Deserializer, Serialize, de};
use serde_json::Value;

/// Deserialize a JSON array, treating Lua's empty `{}` object or `null` as an empty `Vec`.
fn deserialize_vec_or_empty_map<'de, D, T>(deserializer: D) -> Result<Vec<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    struct VecOrEmptyMap<T>(std::marker::PhantomData<T>);

    impl<'de, T: Deserialize<'de>> de::Visitor<'de> for VecOrEmptyMap<T> {
        type Value = Vec<T>;

        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("a JSON array, null, or empty object")
        }

        fn visit_unit<E: de::Error>(self) -> Result<Self::Value, E> {
            Ok(Vec::new())
        }

        fn visit_none<E: de::Error>(self) -> Result<Self::Value, E> {
            Ok(Vec::new())
        }

        fn visit_seq<A: de::SeqAccess<'de>>(self, mut seq: A) -> Result<Self::Value, A::Error> {
            let mut items = Vec::with_capacity(seq.size_hint().unwrap_or(0));
            while let Some(item) = seq.next_element()? {
                items.push(item);
            }
            Ok(items)
        }

        fn visit_map<M: de::MapAccess<'de>>(self, mut map: M) -> Result<Self::Value, M::Error> {
            if map.next_key::<de::IgnoredAny>()?.is_some() {
                return Err(de::Error::custom("expected array or empty object, got non-empty object"));
            }
            Ok(Vec::new())
        }
    }

    deserializer.deserialize_any(VecOrEmptyMap(std::marker::PhantomData))
}

/// Deserialize `active_buffs` accepting integer IDs and ignoring non-integer/empty `{}` entries.
fn deserialize_int_set<'de, D>(deserializer: D) -> Result<Vec<i64>, D::Error>
where
    D: Deserializer<'de>,
{
    let v = Value::deserialize(deserializer)?;
    match v {
        Value::Null => Ok(Vec::new()),
        Value::Array(arr) => Ok(arr.into_iter().filter_map(|item| item.as_i64()).collect()),
        Value::Object(map) if map.is_empty() => Ok(Vec::new()),
        other => Err(serde::de::Error::custom(format!(
            "expected integer array or empty object, got {other}"
        ))),
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct KiteConfig {
    pub enabled: bool,
    pub min_dist: f64,
    pub step_dist: f64,
    pub duration: f64,
    pub cooldown: f64,
}

impl Default for KiteConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            min_dist: 160.0,
            step_dist: 150.0,
            duration: 0.45,
            cooldown: 0.90,
        }
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct HeroInfo {
    #[serde(default = "default_hero_class")]
    pub class: String,
    #[serde(default)]
    pub hp: f64,
    #[serde(default = "default_max_hp")]
    pub max_hp: f64,
    #[serde(default)]
    pub action: String,
    #[serde(default)]
    pub kiting: bool,
}

fn default_hero_class() -> String {
    "default".to_string()
}

fn default_max_hp() -> f64 {
    1.0
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct AbilityInfo {
    pub id: i64,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub regen_max: f64,
    #[serde(default)]
    pub target_mode: Option<i64>,
    #[serde(default)]
    #[allow(dead_code)]
    pub combo: bool,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct EnemyInfo {
    pub id: i64,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub hp: f64,
    #[serde(default)]
    pub max_hp: f64,
    #[serde(default)]
    pub dist: f64,
    #[serde(default)]
    pub action: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ItemInfo {
    pub id: i64,
    #[serde(default = "default_item_name")]
    pub name: String,
    #[serde(default)]
    pub category: String,
    #[serde(default = "default_quality")]
    pub quality: String,
    #[serde(default = "default_quality_rank")]
    pub quality_rank: i64,
    #[serde(default)]
    pub gold: bool,
    #[serde(default)]
    pub quest: bool,
    #[serde(default)]
    pub potion: Option<Value>,
    #[serde(default)]
    pub dist: f64,
}

fn default_item_name() -> String {
    "Item".to_string()
}

fn default_quality() -> String {
    "normal".to_string()
}

fn default_quality_rank() -> i64 {
    1
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct StateSnapshot {
    #[serde(default)]
    pub seq: u64,
    #[serde(default = "default_mode")]
    pub mode: String,
    #[serde(default)]
    pub hero: HeroInfo,
    #[serde(default, deserialize_with = "deserialize_vec_or_empty_map")]
    pub abilities: Vec<AbilityInfo>,
    #[serde(default, deserialize_with = "deserialize_int_set")]
    pub active_buffs: Vec<i64>,
    #[serde(default, deserialize_with = "deserialize_vec_or_empty_map")]
    pub enemies: Vec<EnemyInfo>,
    #[serde(default, deserialize_with = "deserialize_vec_or_empty_map")]
    pub items: Vec<ItemInfo>,
}

fn default_mode() -> String {
    "IDLE".to_string()
}

#[derive(Debug, Clone, Deserialize)]
pub struct CastResult {
    pub ability_id: Option<i64>,
    #[serde(default)]
    pub ok: bool,
    #[serde(default)]
    pub err: Option<Value>,
}

/// Inbound frame decoded from `sacred-ai/main.lua`.
#[derive(Debug, Clone)]
pub enum InboundMessage {
    State(StateSnapshot),
    CastResult(CastResult),
    #[allow(dead_code)]
    Unknown(String),
}

impl InboundMessage {
    pub fn from_json_bytes(bytes: &[u8]) -> Result<Self, serde_json::Error> {
        let raw: Value = serde_json::from_slice(bytes)?;
        let msg_type = raw.get("type").and_then(|v| v.as_str()).unwrap_or("state");
        match msg_type {
            "cast_result" => Ok(Self::CastResult(serde_json::from_value(raw)?)),
            "state" => Ok(Self::State(serde_json::from_value(raw)?)),
            other => {
                // Allow state snapshots without an explicit "type" field (as in tests).
                if raw.get("mode").is_some() || raw.get("hero").is_some() {
                    Ok(Self::State(serde_json::from_value(raw)?))
                } else {
                    Ok(Self::Unknown(other.to_string()))
                }
            }
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TacticalCommand {
    #[serde(rename = "type")]
    pub msg_type: String,
    pub seq: u64,
    pub ttl: f64,
    pub action: String,
    pub target_id: Option<i64>,
    pub ability_id: Option<i64>,
    pub item_id: Option<i64>,
    pub self_cast: bool,
    pub reason: String,
}

impl TacticalCommand {
    pub fn hold(seq: u64, ttl: f64, reason: impl Into<String>) -> Self {
        Self {
            msg_type: "command".to_string(),
            seq,
            ttl,
            action: "hold".to_string(),
            target_id: None,
            ability_id: None,
            item_id: None,
            self_cast: false,
            reason: reason.into(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GuideConfigMessage {
    #[serde(rename = "type")]
    pub msg_type: String,
    pub kite: KiteConfig,
}

impl GuideConfigMessage {
    pub fn new(kite: KiteConfig) -> Self {
        Self {
            msg_type: "guide_config".to_string(),
            kite,
        }
    }
}

/// Outbound frame sent to `sacred-ai/main.lua`.
#[derive(Debug, Clone, Serialize)]
#[serde(untagged)]
pub enum OutboundMessage {
    Command(TacticalCommand),
    GuideConfig(GuideConfigMessage),
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn handles_lua_empty_object_arrays() {
        let json = br#"{
            "type": "state",
            "seq": 10,
            "mode": "IDLE",
            "hero": { "class": "Dark Elf", "hp": 100, "max_hp": 100 },
            "abilities": {},
            "active_buffs": {},
            "enemies": {},
            "items": {}
        }"#;
        let msg = InboundMessage::from_json_bytes(json).expect("valid snapshot");
        match msg {
            InboundMessage::State(s) => {
                assert_eq!(s.seq, 10);
                assert!(s.abilities.is_empty());
                assert!(s.active_buffs.is_empty());
                assert!(s.enemies.is_empty());
                assert!(s.items.is_empty());
            }
            other => panic!("unexpected variant: {other:?}"),
        }
    }
}
