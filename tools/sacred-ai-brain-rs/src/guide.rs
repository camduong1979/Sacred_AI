use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{LazyLock, Mutex};
use std::time::SystemTime;

use regex::Regex;

use crate::protocol::KiteConfig;

static LIST_PREFIX_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^(?:[-*]|\d+\.)\s*").expect("valid list regex"));
static ENTRY_PARAM_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^([a-zA-Z_]+)\s*(?:>=|<=|=|>|<|:)\s*(.+)$").expect("entry regex"));
static KITE_PARAM_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^([a-zA-Z_]+)\s*(?:>=|<=|=|>|<|:)\s*(.+)$").expect("kite regex"));
static NUM_RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\d.]+").expect("num regex"));
static HEADER_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^#{1,6}\s*\[?([a-zA-Z0-9_&\s-]+)\]?").expect("header regex"));
static SLUG_RE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"[^a-z0-9]+").expect("slug regex"));

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum EnemyKind {
    Caster,
    Ranged,
}

impl EnemyKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Caster => "caster",
            Self::Ranged => "ranged",
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct GuideEntry {
    pub name: String,
    pub raw_name: String,
    pub min_enemies: usize,
    pub hp_below: Option<f64>,
    pub when: Option<EnemyKind>,
    pub desc: String,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct ParsedGuide {
    pub buffs: Vec<GuideEntry>,
    pub rotation: Vec<GuideEntry>,
    pub ignore: Vec<String>,
    pub loot: String,
    pub playbook: String,
    pub kite: KiteConfig,
}

pub fn parse_bool(val: &str) -> Option<bool> {
    match val.trim().to_lowercase().as_str() {
        "true" | "1" | "yes" | "on" => Some(true),
        "false" | "0" | "no" | "off" => Some(false),
        _ => None,
    }
}

pub fn parse_entry_line(line: &str) -> Option<GuideEntry> {
    let cleaned = LIST_PREFIX_RE.replace(line.trim(), "");
    let cleaned = cleaned.trim();
    if cleaned.is_empty() {
        return None;
    }

    let mut parts = cleaned.split('|').map(str::trim);
    let first = parts.next()?;
    let raw_name = first.trim_matches(|c: char| c == '*' || c == '`' || c.is_whitespace());
    if raw_name.is_empty() {
        return None;
    }

    let mut entry = GuideEntry {
        name: raw_name.to_lowercase(),
        raw_name: raw_name.to_string(),
        min_enemies: 1,
        hp_below: None,
        when: None,
        desc: String::new(),
    };

    for param in parts {
        let param_trimmed = param.trim();
        if param_trimmed.is_empty() {
            continue;
        }
        let Some(caps) = ENTRY_PARAM_RE.captures(param_trimmed) else {
            if entry.desc.is_empty() {
                entry.desc = param_trimmed.to_string();
            }
            continue;
        };
        let k = caps[1].trim().to_lowercase();
        let raw_v = caps[2].trim();
        let v = raw_v.to_lowercase();

        if matches!(k.as_str(), "desc" | "note" | "info") {
            entry.desc = raw_v.to_string();
            continue;
        }
        if matches!(k.as_str(), "score" | "priority" | "fast" | "spam") {
            // Legacy ranking/fast keys are ignored in Pure AI mode.
            continue;
        }
        if k == "when" {
            match v.as_str() {
                "caster" => entry.when = Some(EnemyKind::Caster),
                "ranged" => entry.when = Some(EnemyKind::Ranged),
                _ => {}
            }
            continue;
        }
        let Some(num_match) = NUM_RE.find(&v) else {
            continue;
        };
        let Ok(val) = num_match.as_str().parse::<f64>() else {
            continue;
        };
        match k.as_str() {
            "min_enemies" | "enemies" => entry.min_enemies = val as usize,
            "hp_below" | "hp" => entry.hp_below = Some(val),
            _ => {}
        }
    }

    Some(entry)
}

fn round_decimals(val: f64, decimals: u32) -> f64 {
    let factor = 10f64.powi(decimals as i32);
    (val * factor).round() / factor
}

pub fn parse_kite_line(line: &str, kite_cfg: &mut KiteConfig) -> bool {
    let cleaned = LIST_PREFIX_RE.replace(line.trim(), "");
    let cleaned = cleaned.trim();
    if cleaned.is_empty() {
        return false;
    }

    let mut explicit_enabled = false;
    for param in cleaned.split('|') {
        let Some(caps) = KITE_PARAM_RE.captures(param.trim()) else {
            continue;
        };
        let k = caps[1].trim().to_lowercase();
        let v = caps[2].trim().to_lowercase();
        if matches!(k.as_str(), "enabled" | "enable" | "kite") {
            if let Some(b) = parse_bool(&v) {
                kite_cfg.enabled = b;
                explicit_enabled = true;
            }
            continue;
        }
        let Some(num_match) = NUM_RE.find(&v) else {
            continue;
        };
        let Ok(val) = num_match.as_str().parse::<f64>() else {
            continue;
        };
        match k.as_str() {
            "min_dist" | "trigger_dist" | "dist" => {
                kite_cfg.min_dist = round_decimals(val.clamp(60.0, 350.0), 1);
            }
            "step" | "step_dist" => {
                kite_cfg.step_dist = round_decimals(val.clamp(60.0, 320.0), 1);
            }
            "duration" | "dur" => {
                kite_cfg.duration = round_decimals(val.clamp(0.15, 1.2), 2);
            }
            "cooldown" | "cd" => {
                kite_cfg.cooldown = round_decimals(val.clamp(0.25, 4.0), 2);
            }
            _ => {}
        }
    }
    explicit_enabled
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Section {
    Buffs,
    Rotation,
    Kite,
    Ignore,
    Loot,
    Playbook,
}

pub fn parse_guide_markdown(raw_text: &str) -> ParsedGuide {
    let mut section: Option<Section> = None;
    let mut buffs = Vec::new();
    let mut rotation = Vec::new();
    let mut ignore = Vec::new();
    let mut loot_lines = Vec::new();
    let mut playbook_lines = Vec::new();
    let mut kite_cfg = KiteConfig::default();
    let mut has_kite_section = false;
    let mut kite_explicit_enabled = false;

    for line in raw_text.lines() {
        let stripped = line.trim();
        if stripped.is_empty() {
            continue;
        }
        if let Some(caps) = HEADER_RE.captures(stripped) {
            let title = caps[1].trim().to_lowercase();
            if title.contains("buff") {
                section = Some(Section::Buffs);
            } else if title.contains("rotation") {
                section = Some(Section::Rotation);
            } else if title.contains("kite") || title.contains("kiting") || title.contains("hit") {
                section = Some(Section::Kite);
                has_kite_section = true;
            } else if title.contains("ignore") {
                section = Some(Section::Ignore);
            } else if title.contains("loot") {
                section = Some(Section::Loot);
            } else if title.contains("playbook") || title.contains("strategy") {
                section = Some(Section::Playbook);
            } else {
                section = None;
            }
            continue;
        }

        match section {
            Some(Section::Buffs) => {
                if let Some(item) = parse_entry_line(stripped) {
                    buffs.push(item);
                }
            }
            Some(Section::Rotation) => {
                if let Some(item) = parse_entry_line(stripped) {
                    rotation.push(item);
                }
            }
            Some(Section::Kite) => {
                if parse_kite_line(stripped, &mut kite_cfg) {
                    kite_explicit_enabled = true;
                }
            }
            Some(Section::Ignore) => {
                if let Some(item) = parse_entry_line(stripped) {
                    ignore.push(item.name);
                }
            }
            Some(Section::Loot) => {
                loot_lines.push(stripped.to_string());
            }
            Some(Section::Playbook) => {
                playbook_lines.push(stripped.to_string());
            }
            None => {}
        }
    }

    let loot_text: String = loot_lines.join(" ").chars().take(400).collect();
    let playbook_text: String = playbook_lines.join(" ").chars().take(400).collect();
    if has_kite_section {
        if !kite_explicit_enabled {
            kite_cfg.enabled = true;
        }
    } else {
        let pb_lower = playbook_text.to_lowercase();
        if ["hit & run", "hit and run", "kiting", "thả diều"]
            .iter()
            .any(|kw| pb_lower.contains(kw))
        {
            kite_cfg.enabled = true;
        }
    }

    ParsedGuide {
        buffs,
        rotation,
        ignore,
        loot: loot_text,
        playbook: playbook_text,
        kite: kite_cfg,
    }
}

struct GuideState {
    cache: HashMap<String, (SystemTime, ParsedGuide)>,
    active_key: Option<String>,
}

/// Maps hero class -> `guides/<class>.md` and hot-reloads on file mtime change.
pub struct GuideManager {
    guides_dir: PathBuf,
    state: Mutex<GuideState>,
}

impl GuideManager {
    pub fn new(guides_dir: impl Into<PathBuf>) -> Self {
        Self {
            guides_dir: guides_dir.into(),
            state: Mutex::new(GuideState {
                cache: HashMap::new(),
                active_key: None,
            }),
        }
    }

    pub fn guides_dir(&self) -> &Path {
        &self.guides_dir
    }

    fn normalize_class(hero_class: &str) -> String {
        let lower = hero_class.trim().to_lowercase();
        let slug = SLUG_RE.replace_all(&lower, "_");
        let trimmed = slug.trim_matches('_');
        if trimmed.is_empty() {
            "default".to_string()
        } else {
            trimmed.to_string()
        }
    }

    fn class_alias(slug_no_underscore: &str, slug: &str) -> String {
        match slug_no_underscore {
            "darkelf" => "dark_elf".to_string(),
            "woodelf" => "wood_elf".to_string(),
            "battlemage" => "battle_mage".to_string(),
            _ => slug.to_string(),
        }
    }

    fn resolve_guide_path(&self, hero_class: &str) -> Option<PathBuf> {
        let slug = Self::normalize_class(hero_class);
        let compact = slug.replace('_', "");
        let alias = Self::class_alias(&compact, &slug);

        let candidates = [
            format!("{slug}.md"),
            format!("{slug}.txt"),
            format!("{alias}.md"),
            format!("{alias}.txt"),
            "default.md".to_string(),
            "default.txt".to_string(),
        ];

        for candidate in candidates {
            let path = self.guides_dir.join(candidate);
            if path.is_file() {
                return Some(path);
            }
        }
        None
    }

    fn fmt_rule(rule: &GuideEntry) -> String {
        rule.raw_name.clone()
    }

    pub fn get_guide(&self, hero_class: &str) -> ParsedGuide {
        let Some(path) = self.resolve_guide_path(hero_class) else {
            return ParsedGuide::default();
        };

        let Ok(meta) = fs::metadata(&path) else {
            return ParsedGuide::default();
        };
        let Ok(mtime) = meta.modified() else {
            return ParsedGuide::default();
        };

        let guide_name = path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("default.md")
            .to_string();

        {
            let mut guard = self.state.lock().expect("guide mutex");
            if let Some((cached_mtime, cached_guide)) = guard.cache.get(&guide_name).cloned()
                && cached_mtime == mtime
            {
                let key = format!("{hero_class}:{guide_name}");
                if guard.active_key.as_deref() != Some(&key) {
                    guard.active_key = Some(key);
                    println!("[Guide] Active: {guide_name} for class='{hero_class}'");
                }
                return cached_guide;
            }
        }

        let Ok(raw) = fs::read_to_string(&path) else {
            return ParsedGuide::default();
        };
        let parsed = parse_guide_markdown(&raw);

        {
            let mut guard = self.state.lock().expect("guide mutex");
            guard.cache.insert(guide_name.clone(), (mtime, parsed.clone()));
            guard.active_key = Some(format!("{hero_class}:{guide_name}"));
        }

        let k = &parsed.kite;
        let kite_str = if k.enabled {
            format!(
                "ON(step={:.0},dur={:.2}s,cd={:.2}s)",
                k.step_dist, k.duration, k.cooldown
            )
        } else {
            "OFF".to_string()
        };
        let buffs_fmt: Vec<String> = parsed.buffs.iter().map(Self::fmt_rule).collect();
        let rot_fmt: Vec<String> = parsed.rotation.iter().map(Self::fmt_rule).collect();
        let loot_flag = if parsed.loot.is_empty() { "none" } else { "set" };
        println!(
            "[Guide] Loaded {guide_name} (class='{hero_class}'): Buffs={buffs_fmt:?} | Rotation={rot_fmt:?} | Kite={kite_str} | Loot={loot_flag} | Ignore={:?}",
            parsed.ignore
        );
        parsed
    }
}
