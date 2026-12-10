use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;
use tokio::sync::Notify;

use crate::guide::{EnemyKind, GuideManager, parse_entry_line, parse_guide_markdown};
use crate::harness::{
    BrainWorker, FrameSink, PlannerFuture, PureAiPlanner, SendFuture, handle_client,
};
use crate::llm::{
    OllamaClient, build_combat_command_from_content, build_loot_command_from_content,
};
use crate::planner::{EligibleAbility, collect_eligible_abilities, detect_enemy_kinds};
use crate::protocol::{
    AbilityInfo, EnemyInfo, HeroInfo, ItemInfo, KiteConfig, OutboundMessage, StateSnapshot,
    TacticalCommand,
};

fn rust_guides_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("guides")
}

fn ab(id: i64, name: &str, ready: bool, regen_max: f64, target_mode: Option<i64>) -> AbilityInfo {
    AbilityInfo {
        id,
        name: name.to_string(),
        ready,
        regen_max,
        target_mode,
        combo: false,
    }
}

fn enemy(id: i64, name: &str, action: &str, hp: f64, dist: f64) -> EnemyInfo {
    EnemyInfo {
        id,
        name: name.to_string(),
        hp,
        max_hp: hp,
        dist,
        action: action.to_string(),
    }
}

fn make_state(seq: u64, mode: &str, abilities: Vec<AbilityInfo>, enemies: Vec<EnemyInfo>) -> StateSnapshot {
    StateSnapshot {
        seq,
        mode: mode.to_string(),
        hero: HeroInfo {
            class: "darkelf".to_string(),
            hp: 100.0,
            max_hp: 100.0,
            action: "idle".to_string(),
            kiting: false,
        },
        active_buffs: vec![],
        abilities,
        enemies,
        items: vec![],
    }
}

struct MockSink {
    sent: Mutex<Vec<OutboundMessage>>,
    on_send: Option<Arc<Notify>>,
    min_notify_count: usize,
}

impl MockSink {
    fn new() -> Self {
        Self {
            sent: Mutex::new(Vec::new()),
            on_send: None,
            min_notify_count: 1,
        }
    }

    fn with_notify(notify: Arc<Notify>, min_count: usize) -> Self {
        Self {
            sent: Mutex::new(Vec::new()),
            on_send: Some(notify),
            min_notify_count: min_count,
        }
    }

    fn commands(&self) -> Vec<TacticalCommand> {
        self.sent
            .lock()
            .unwrap()
            .iter()
            .filter_map(|m| match m {
                OutboundMessage::Command(c) => Some(c.clone()),
                OutboundMessage::GuideConfig(_) => None,
            })
            .collect()
    }
}

impl FrameSink for MockSink {
    fn send_msg(&self, msg: OutboundMessage) -> SendFuture {
        let mut guard = self.sent.lock().unwrap();
        guard.push(msg);
        if guard.len() >= self.min_notify_count
            && let Some(n) = &self.on_send
        {
            n.notify_waiters();
        }
        Box::pin(async { Ok(()) })
    }
}

#[test]
fn test_loads_real_rust_guides_with_desc_and_loot() {
    let mgr = GuideManager::new(rust_guides_dir());

    let dark = mgr.get_guide("darkelf");
    assert!(!dark.buffs.is_empty());
    assert!(!dark.rotation.is_empty());
    assert!(!dark.loot.is_empty());
    assert!(!dark.playbook.is_empty());
    assert!(dark.buffs.iter().any(|b| b.name == "testosterone" && !b.desc.is_empty()));
    assert!(dark.rotation.iter().any(|r| r.name == "poison mist" && !r.desc.is_empty()));

    let wood = mgr.get_guide("woodelf");
    assert!(wood.buffs.iter().any(|b| b.name == "quick as a flash" && !b.desc.is_empty()));
    assert!(wood.rotation.iter().any(|r| r.name == "thorn bush" && !r.desc.is_empty()));
    assert!(!wood.loot.is_empty());

    let def = mgr.get_guide("seraphim");
    assert!(!def.loot.is_empty());
    assert!(!def.playbook.is_empty());
}

#[test]
fn test_parse_entry_line_desc_comparisons_and_ignores_legacy_keys() {
    let e1 = parse_entry_line("- Poison Mist | enemies>=2 | score=140 | fast=true | desc=AoE poison cloud").unwrap();
    assert_eq!(e1.name, "poison mist");
    assert_eq!(e1.min_enemies, 2);
    assert_eq!(e1.desc, "AoE poison cloud");

    let e2 = parse_entry_line("- Heal | hp<55 | note=Emergency heal").unwrap();
    assert_eq!(e2.hp_below, Some(55.0));
    assert_eq!(e2.desc, "Emergency heal");

    let e3 = parse_entry_line("- Pak-Dain | when=ranged | Projectile Shield").unwrap();
    assert_eq!(e3.when, Some(EnemyKind::Ranged));
    assert_eq!(e3.desc, "Projectile Shield");

    let guide = parse_guide_markdown(
        r#"
        ## [Kite]
        - min_dist=170 | step=140 | duration=0.4 | cooldown=0.9
        ## [Loot]
        Pick up gold and rare+ items.
        "#,
    );
    assert_eq!(
        guide.kite,
        KiteConfig {
            enabled: true,
            min_dist: 170.0,
            step_dist: 140.0,
            duration: 0.4,
            cooldown: 0.9,
        }
    );
    assert_eq!(guide.loot, "Pick up gold and rare+ items.");
}

#[test]
fn test_collect_eligible_abilities_whitelist_grace_and_conditions() {
    let guide = parse_guide_markdown(
        r#"
        ## [Buffs]
        - Testosterone | desc=Boost melee
        - Pak-Dain | when=ranged | desc=Anti ranged
        - Healing Shield | hp<60 | desc=Emergency shield
        ## [Rotation]
        1. Multiple Shot | enemies>=2 | desc=AoE shot
        2. Explosive Charge | desc=Fire burst
        ## [Ignore]
        - Combo 1
        "#,
    );

    let abilities = vec![
        ab(1047, "Testosterone", true, 10.0, Some(5)),
        ab(1045, "Pak-Dain (Projectile Deflection)", true, 10.0, Some(5)),
        ab(1099, "Healing Shield", true, 12.0, Some(5)),
        ab(1005, "Multiple Shot", true, 8.0, Some(1)),
        ab(1049, "Explosive Charge", true, 2.0, Some(1)),
        ab(1053, "Battle Fog", true, 12.0, Some(5)),
        ab(512, "Combo 1", true, 8.0, None),
    ];

    let mut state = make_state(1, "COMBAT", abilities, vec![enemy(1, "Goblin", "MELEE", 100.0, 90.0)]);
    state.active_buffs = vec![1047];

    // hp=90 (>=60), 1 melee enemy -> Testosterone active, Pak-Dain no_ranged, Healing Shield hp>=60, Multiple Shot min_enemies=2, Battle Fog not whitelisted, Combo 1 ignored.
    let kinds = detect_enemy_kinds(&state.enemies);
    let (eligible, self_cast, dbg) =
        collect_eligible_abilities(&state, &guide, &HashMap::new(), Some(&kinds), Instant::now());
    assert_eq!(eligible.iter().map(|a| a.id).collect::<Vec<_>>(), vec![1049]);
    assert!(self_cast.is_empty());
    assert!(dbg.iter().any(|d| d.contains("(1047):active")));
    assert!(dbg.iter().any(|d| d.contains("(1045):no_ranged")));
    assert!(dbg.iter().any(|d| d.contains("(1099):hp>=60")));

    // Test 3.0s buff grace window vs dynamic rotation grace
    let now = Instant::now();
    state.active_buffs.clear();
    state.hero.hp = 50.0;
    state.enemies.push(enemy(2, "Skeleton Archer", "SHOOT", 80.0, 180.0));
    let kinds2 = detect_enemy_kinds(&state.enemies);
    let last_cast = HashMap::from([
        (1047, now - Duration::from_secs_f64(2.2)), // still inside 3.0s buff grace
        (1049, now - Duration::from_secs_f64(1.5)), // past 1.4s dynamic rotation grace
    ]);
    let (eligible2, self_cast2, dbg2) =
        collect_eligible_abilities(&state, &guide, &last_cast, Some(&kinds2), now);
    let ids2: Vec<i64> = eligible2.iter().map(|a| a.id).collect();
    assert!(!ids2.contains(&1047));
    assert!(dbg2.iter().any(|d| d.contains("(1047):grace(")));
    assert_eq!(ids2, vec![1045, 1099, 1005, 1049]);
    assert!(self_cast2.contains(&1045));
    assert!(self_cast2.contains(&1099));
}

#[test]
fn test_build_combat_command_respects_pure_ai_choices() {
    let eligible = vec![
        EligibleAbility {
            id: 1047,
            name: "Testosterone".to_string(),
            role: "buff".to_string(),
            regen_max: 10.0,
            desc: "Boost melee".to_string(),
        },
        EligibleAbility {
            id: 1049,
            name: "Explosive Charge".to_string(),
            role: "combat".to_string(),
            regen_max: 4.0,
            desc: "Fire burst".to_string(),
        },
    ];
    let self_cast_ids = HashSet::from([1047]);
    let state = make_state(
        10,
        "COMBAT",
        vec![
            ab(1047, "Testosterone", true, 10.0, Some(5)),
            ab(1049, "Explosive Charge", true, 4.0, Some(1)),
        ],
        vec![enemy(500, "Goblin Shaman", "CAST", 120.0, 160.0)],
    );

    // 1. LLM chooses attack even when buff & skill are ready -> NOT overridden!
    let (atk_cmd, _) = build_combat_command_from_content(
        r#"{"action":"attack","target_id":500,"ability_id":null,"reason":"save cooldown on very long explanation"}"#,
        &state,
        &eligible,
        &self_cast_ids,
        &[],
    );
    assert_eq!(atk_cmd.action, "attack");
    assert_eq!(atk_cmd.ttl, 4.5);
    assert_eq!(atk_cmd.target_id, Some(500));
    assert_eq!(atk_cmd.ability_id, None);
    assert!(atk_cmd.reason.chars().count() <= 24);
    assert_eq!(atk_cmd.reason, "save cooldown on very lo");

    // 2. LLM chooses kite -> target_id & ability_id cleared
    let (kite_cmd, _) = build_combat_command_from_content(
        r#"{"action":"kite","target_id":500,"ability_id":1049,"reason":"reposition"}"#,
        &state,
        &eligible,
        &self_cast_ids,
        &[],
    );
    assert_eq!(kite_cmd.action, "kite");
    assert_eq!(kite_cmd.target_id, None);
    assert_eq!(kite_cmd.ability_id, None);

    // 3. LLM chooses hold -> stays hold
    let (hold_cmd, _) = build_combat_command_from_content(
        r#"{"action":"hold","target_id":null,"ability_id":null,"reason":"wait"}"#,
        &state,
        &eligible,
        &self_cast_ids,
        &[],
    );
    assert_eq!(hold_cmd.action, "hold");

    // 4. Self-buff cast clears target_id and sets self_cast=true
    let (buff_cmd, _) = build_combat_command_from_content(
        r#"{"action":"cast_ability","target_id":500,"ability_id":1047,"reason":"buff up"}"#,
        &state,
        &eligible,
        &self_cast_ids,
        &[],
    );
    assert_eq!(buff_cmd.action, "cast_ability");
    assert_eq!(buff_cmd.ability_id, Some(1047));
    assert_eq!(buff_cmd.target_id, None);
    assert!(buff_cmd.self_cast);

    // 5. Invalid ability_id falls back safely to hold (no force-skill)
    let (bad_cmd, _) = build_combat_command_from_content(
        r#"{"action":"cast_ability","target_id":500,"ability_id":9999,"reason":"hallucinated"}"#,
        &state,
        &eligible,
        &self_cast_ids,
        &[],
    );
    assert_eq!(bad_cmd.action, "hold");
    assert_eq!(bad_cmd.ability_id, None);
    assert_eq!(bad_cmd.reason, "invalid-ability");
}

#[test]
fn test_build_loot_command_validation() {
    let mut state = make_state(55, "LOOT", vec![], vec![]);
    state.items = vec![
        ItemInfo {
            id: 10,
            name: "Cracked Club".to_string(),
            category: "weapon".to_string(),
            quality: "normal".to_string(),
            quality_rank: 1,
            gold: false,
            quest: false,
            potion: None,
            dist: 50.0,
        },
        ItemInfo {
            id: 99,
            name: "Elven Bow".to_string(),
            category: "weapon".to_string(),
            quality: "rare".to_string(),
            quality_rank: 3,
            gold: false,
            quest: false,
            potion: None,
            dist: 85.0,
        },
    ];

    let (pick_cmd, _) = build_loot_command_from_content(
        r#"{"action":"pickup","item_id":99,"reason":"rare bow"}"#,
        &state,
    );
    assert_eq!(pick_cmd.action, "pickup");
    assert_eq!(pick_cmd.item_id, Some(99));

    let (hold_cmd, _) = build_loot_command_from_content(
        r#"{"action":"hold","item_id":10,"reason":"skip trash"}"#,
        &state,
    );
    assert_eq!(hold_cmd.action, "hold");
    assert_eq!(hold_cmd.item_id, None);

    let (bad_cmd, _) = build_loot_command_from_content(
        r#"{"action":"pickup","item_id":777,"reason":"missing item"}"#,
        &state,
    );
    assert_eq!(bad_cmd.action, "hold");
    assert_eq!(bad_cmd.item_id, None);
}

struct ModeTransitionPlanner {
    combat_called: Arc<Notify>,
}

impl PureAiPlanner for ModeTransitionPlanner {
    fn plan_combat(
        &self,
        state: StateSnapshot,
        _guide: crate::guide::ParsedGuide,
        _last_cast: HashMap<i64, Instant>,
        _recent_actions: Vec<String>,
    ) -> PlannerFuture {
        let combat_called = Arc::clone(&self.combat_called);
        Box::pin(async move {
            combat_called.notify_waiters();
            tokio::time::sleep(Duration::from_millis(80)).await;
            Ok((
                TacticalCommand {
                    msg_type: "command".to_string(),
                    seq: state.seq,
                    ttl: 2.0,
                    action: "attack".to_string(),
                    target_id: Some(500),
                    ability_id: None,
                    item_id: None,
                    self_cast: false,
                    reason: "stale combat".to_string(),
                },
                "combat".to_string(),
            ))
        })
    }

    fn plan_loot(&self, state: StateSnapshot, _guide: crate::guide::ParsedGuide) -> PlannerFuture {
        Box::pin(async move {
            Ok((
                TacticalCommand {
                    msg_type: "command".to_string(),
                    seq: state.seq,
                    ttl: 2.0,
                    action: "pickup".to_string(),
                    target_id: None,
                    ability_id: None,
                    item_id: state.items.first().map(|i| i.id),
                    self_cast: false,
                    reason: "loot gold".to_string(),
                },
                "loot".to_string(),
            ))
        })
    }
}

#[tokio::test]
async fn test_mode_transition_drops_stale_combat_and_routes_loot() {
    let sink = Arc::new(MockSink::new());
    let called = Arc::new(Notify::new());
    let guides = Arc::new(GuideManager::new(rust_guides_dir()));
    let worker = BrainWorker::start(
        Arc::clone(&sink) as Arc<dyn FrameSink>,
        guides,
        Arc::new(ModeTransitionPlanner {
            combat_called: Arc::clone(&called),
        }),
    );

    let notified = called.notified();
    worker.sync_mode("COMBAT", 12);
    worker.submit(make_state(
        12,
        "COMBAT",
        vec![],
        vec![enemy(500, "Goblin", "MELEE", 100.0, 120.0)],
    ));
    tokio::time::timeout(Duration::from_secs(2), notified)
        .await
        .unwrap();

    // Combat ends -> switch to LOOT while seq=12 combat LLM call is still running
    let mut loot_state = make_state(13, "LOOT", vec![], vec![]);
    loot_state.items = vec![ItemInfo {
        id: 77,
        name: "Gold".to_string(),
        category: "gold".to_string(),
        quality: "normal".to_string(),
        quality_rank: 1,
        gold: true,
        quest: false,
        potion: None,
        dist: 40.0,
    }];
    worker.sync_mode("LOOT", 13);
    worker.submit(loot_state);

    tokio::time::timeout(Duration::from_secs(2), async {
        while sink.commands().is_empty() {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .unwrap();
    tokio::time::sleep(Duration::from_millis(60)).await;
    worker.stop().await;

    let cmds = sink.commands();
    assert_eq!(cmds.len(), 1);
    assert_eq!(cmds[0].seq, 13);
    assert_eq!(cmds[0].action, "pickup");
    assert_eq!(cmds[0].item_id, Some(77));
}

struct GracePlanner;

impl PureAiPlanner for GracePlanner {
    fn plan_combat(
        &self,
        state: StateSnapshot,
        guide: crate::guide::ParsedGuide,
        last_cast: HashMap<i64, Instant>,
        _recent_actions: Vec<String>,
    ) -> PlannerFuture {
        Box::pin(async move {
            let (eligible, _, _) = collect_eligible_abilities(
                &state,
                &guide,
                &last_cast,
                None,
                Instant::now(),
            );
            if let Some(first) = eligible.first() {
                Ok((
                    TacticalCommand {
                        msg_type: "command".to_string(),
                        seq: state.seq,
                        ttl: 2.0,
                        action: "cast_ability".to_string(),
                        target_id: state.enemies.first().map(|e| e.id),
                        ability_id: Some(first.id),
                        item_id: None,
                        self_cast: false,
                        reason: "cast".to_string(),
                    },
                    "cast".to_string(),
                ))
            } else {
                Ok((
                    TacticalCommand {
                        msg_type: "command".to_string(),
                        seq: state.seq,
                        ttl: 2.0,
                        action: "attack".to_string(),
                        target_id: state.enemies.first().map(|e| e.id),
                        ability_id: None,
                        item_id: None,
                        self_cast: false,
                        reason: "attack".to_string(),
                    },
                    "atk".to_string(),
                ))
            }
        })
    }

    fn plan_loot(&self, state: StateSnapshot, _guide: crate::guide::ParsedGuide) -> PlannerFuture {
        Box::pin(async move { Ok((TacticalCommand::hold(state.seq, 1.5, "hold"), "loot".to_string())) })
    }
}

#[tokio::test]
async fn test_dispatch_sets_last_cast_grace_before_cast_result() {
    let guides = Arc::new(GuideManager::new(rust_guides_dir()));
    let notify = Arc::new(Notify::new());
    let sink = Arc::new(MockSink::with_notify(Arc::clone(&notify), 1));
    let worker = BrainWorker::start(
        Arc::clone(&sink) as Arc<dyn FrameSink>,
        guides,
        Arc::new(GracePlanner),
    );

    let mut snap = make_state(
        100,
        "COMBAT",
        vec![
            ab(37, "Quick as a Flash", true, 10.0, Some(5)),
            ab(41, "Call of the Ancestors", true, 10.0, Some(5)),
            ab(38, "Thorn Bush", true, 4.0, Some(1)),
        ],
        vec![enemy(4498, "Goblin", "MELEE", 100.0, 120.0)],
    );
    snap.hero.class = "woodelf".to_string();
    snap.active_buffs = vec![37, 41];

    worker.submit(snap.clone());
    tokio::time::timeout(Duration::from_secs(2), async {
        while sink.commands().is_empty() {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .unwrap();
    tokio::time::sleep(Duration::from_millis(20)).await;
    assert!(worker.has_last_cast(38));

    snap.seq = 101;
    worker.submit(snap);
    tokio::time::timeout(Duration::from_secs(2), async {
        while sink.commands().len() < 2 {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .unwrap();
    worker.stop().await;

    let cmds = sink.commands();
    assert_eq!(cmds[0].action, "cast_ability");
    assert_eq!(cmds[0].ability_id, Some(38));
    assert_eq!(cmds[1].action, "attack");
    assert_eq!(cmds[1].ability_id, None);
}

#[tokio::test]
async fn test_handle_client_skips_busy_and_kiting_snapshots() {
    let (mut client_w, server_r) = tokio::io::duplex(8192);
    let sink = Arc::new(MockSink::new());
    let guides = Arc::new(GuideManager::new(rust_guides_dir()));
    let called = Arc::new(Mutex::new(Vec::<u64>::new()));

    struct RecordingPlanner(Arc<Mutex<Vec<u64>>>);
    impl PureAiPlanner for RecordingPlanner {
        fn plan_combat(
            &self,
            state: StateSnapshot,
            _guide: crate::guide::ParsedGuide,
            _last_cast: HashMap<i64, Instant>,
            _recent_actions: Vec<String>,
        ) -> PlannerFuture {
            let log = Arc::clone(&self.0);
            Box::pin(async move {
                log.lock().unwrap().push(state.seq);
                Ok((
                    TacticalCommand::hold(state.seq, 1.2, "ok"),
                    "ok".to_string(),
                ))
            })
        }

        fn plan_loot(&self, state: StateSnapshot, _guide: crate::guide::ParsedGuide) -> PlannerFuture {
            let log = Arc::clone(&self.0);
            Box::pin(async move {
                log.lock().unwrap().push(state.seq);
                Ok((
                    TacticalCommand::hold(state.seq, 1.2, "loot"),
                    "loot".to_string(),
                ))
            })
        }
    }

    let handle = tokio::spawn(handle_client(
        server_r,
        Arc::clone(&sink) as Arc<dyn FrameSink>,
        guides,
        Arc::new(RecordingPlanner(Arc::clone(&called))),
    ));

    let write_json = |json_str: &str| {
        let bytes = json_str.as_bytes().to_vec();
        let mut frame = (bytes.len() as u16).to_le_bytes().to_vec();
        frame.extend_from_slice(&bytes);
        frame
    };

    // seq=1: hero mid-ability (should be skipped)
    let f1 = write_json(
        r#"{"type":"state","seq":1,"mode":"COMBAT","hero":{"class":"darkelf","hp":100,"max_hp":100,"action":"ability","kiting":false},"enemies":[{"id":1,"name":"Orc","hp":50,"max_hp":50,"dist":80,"action":"MELEE"}]}"#,
    );
    client_w.write_all(&f1).await.unwrap();

    // seq=2: hero kiting (should be skipped)
    let f2 = write_json(
        r#"{"type":"state","seq":2,"mode":"COMBAT","hero":{"class":"darkelf","hp":100,"max_hp":100,"action":"walking","kiting":true},"enemies":[{"id":1,"name":"Orc","hp":50,"max_hp":50,"dist":80,"action":"MELEE"}]}"#,
    );
    client_w.write_all(&f2).await.unwrap();

    // seq=3: hero idle in combat (should reach planner)
    let f3 = write_json(
        r#"{"type":"state","seq":3,"mode":"COMBAT","hero":{"class":"darkelf","hp":100,"max_hp":100,"action":"idle","kiting":false},"enemies":[{"id":1,"name":"Orc","hp":50,"max_hp":50,"dist":80,"action":"MELEE"}]}"#,
    );
    client_w.write_all(&f3).await.unwrap();

    tokio::time::timeout(Duration::from_secs(2), async {
        while called.lock().unwrap().is_empty() {
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
    })
    .await
    .unwrap();

    drop(client_w);
    handle.await.unwrap();

    assert_eq!(*called.lock().unwrap(), vec![3]);
}

#[tokio::test]
async fn test_loot_deduplicates_recent_pickup_item() {
    let sink = Arc::new(MockSink::new());
    let guides = Arc::new(GuideManager::new(rust_guides_dir()));
    let loot_calls = Arc::new(Mutex::new(Vec::<u64>::new()));

    struct CountingLootPlanner(Arc<Mutex<Vec<u64>>>);
    impl PureAiPlanner for CountingLootPlanner {
        fn plan_combat(
            &self,
            state: StateSnapshot,
            _guide: crate::guide::ParsedGuide,
            _last_cast: HashMap<i64, Instant>,
            _recent_actions: Vec<String>,
        ) -> PlannerFuture {
            Box::pin(async move {
                Ok((TacticalCommand::hold(state.seq, 1.2, "hold"), "combat".to_string()))
            })
        }

        fn plan_loot(&self, state: StateSnapshot, _guide: crate::guide::ParsedGuide) -> PlannerFuture {
            let calls = Arc::clone(&self.0);
            Box::pin(async move {
                calls.lock().unwrap().push(state.seq);
                Ok((
                    TacticalCommand {
                        msg_type: "command".to_string(),
                        seq: state.seq,
                        ttl: 2.0,
                        action: "pickup".to_string(),
                        target_id: None,
                        ability_id: None,
                        item_id: state.items.first().map(|i| i.id),
                        self_cast: false,
                        reason: "pick gold".to_string(),
                    },
                    "loot".to_string(),
                ))
            })
        }
    }

    let worker = BrainWorker::start(
        Arc::clone(&sink) as Arc<dyn FrameSink>,
        guides,
        Arc::new(CountingLootPlanner(Arc::clone(&loot_calls))),
    );

    let item = ItemInfo {
        id: 4703,
        name: "Gold".to_string(),
        category: "gold".to_string(),
        quality: "normal".to_string(),
        quality_rank: 1,
        gold: true,
        quest: false,
        potion: None,
        dist: 40.0,
    };

    let mut snap1 = make_state(330, "LOOT", vec![], vec![]);
    snap1.items = vec![item.clone()];
    worker.sync_mode("LOOT", 330);
    worker.submit(snap1);

    tokio::time::timeout(Duration::from_secs(2), async {
        while sink.commands().is_empty() {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .unwrap();

    // Second LOOT snapshot with the exact same item_id within 4s should be skipped
    let mut snap2 = make_state(334, "LOOT", vec![], vec![]);
    snap2.items = vec![item];
    worker.submit(snap2);
    tokio::time::sleep(Duration::from_millis(60)).await;
    worker.stop().await;

    assert_eq!(*loot_calls.lock().unwrap(), vec![330]);
    assert_eq!(sink.commands().len(), 1);
}

#[tokio::test]
async fn test_ollama_client_combat_and_loot_over_mock_http() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let captured = Arc::new(Mutex::new(Vec::<String>::new()));
    let captured_srv = Arc::clone(&captured);

    tokio::spawn(async move {
        for reply in [
            r#"{"message":{"content":"{\"action\":\"attack\",\"target_id\":500,\"ability_id\":null,\"reason\":\"focus caster first\"}"}}"#,
            r#"{"message":{"content":"{\"action\":\"pickup\",\"item_id\":99,\"reason\":\"pick rare bow\"}"}}"#,
        ] {
            if let Ok((mut stream, _)) = listener.accept().await {
                let mut buf = [0u8; 8192];
                let n = stream.read(&mut buf).await.unwrap_or(0);
                captured_srv
                    .lock()
                    .unwrap()
                    .push(String::from_utf8_lossy(&buf[..n]).to_string());
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    reply.len(),
                    reply
                );
                let _ = stream.write_all(resp.as_bytes()).await;
            }
        }
    });

    let mgr = GuideManager::new(rust_guides_dir());
    let guide = mgr.get_guide("woodelf");
    let client = OllamaClient::new(format!("http://{addr}/api/chat"), "test-model").unwrap();

    let combat_state = make_state(
        77,
        "COMBAT",
        vec![ab(37, "Quick as a Flash", true, 10.0, Some(5))],
        vec![enemy(500, "Goblin Shaman", "CAST", 100.0, 120.0)],
    );
    let (combat_cmd, _) = client
        .query_combat(&combat_state, &guide, &HashMap::new(), &[], Instant::now())
        .await
        .unwrap();
    assert_eq!(combat_cmd.action, "attack");
    assert_eq!(combat_cmd.ttl, 4.5);
    assert_eq!(combat_cmd.target_id, Some(500));
    assert_eq!(combat_cmd.reason, "focus caster first");

    let mut loot_state = make_state(78, "LOOT", vec![], vec![]);
    loot_state.items = vec![ItemInfo {
        id: 99,
        name: "Elven Bow".to_string(),
        category: "weapon".to_string(),
        quality: "rare".to_string(),
        quality_rank: 3,
        gold: false,
        quest: false,
        potion: None,
        dist: 85.0,
    }];
    let (loot_cmd, _) = client.query_loot(&loot_state, &guide).await.unwrap();
    assert_eq!(loot_cmd.action, "pickup");
    assert_eq!(loot_cmd.item_id, Some(99));
    assert_eq!(loot_cmd.reason, "pick rare bow");

    let reqs = captured.lock().unwrap();
    assert!(reqs[0].contains("nearest_dist"));
    assert!(reqs[0].contains("kite_min_dist"));
}
