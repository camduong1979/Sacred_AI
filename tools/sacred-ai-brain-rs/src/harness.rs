use std::collections::{HashMap, HashSet};
use std::future::Future;
use std::pin::Pin;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tokio::io::AsyncRead;
use tokio::sync::Notify;
use tokio::task::JoinHandle;

use crate::guide::{GuideManager, ParsedGuide};
use crate::llm::OllamaClient;
use crate::pipe::{PipeWriter, is_disconnect_error, read_frame};
use crate::protocol::{
    CastResult, GuideConfigMessage, InboundMessage, KiteConfig, OutboundMessage, StateSnapshot,
    TacticalCommand,
};

pub type PlannerFuture =
    Pin<Box<dyn Future<Output = anyhow::Result<(TacticalCommand, String)>> + Send>>;

pub trait PureAiPlanner: Send + Sync + 'static {
    fn plan_combat(
        &self,
        state: StateSnapshot,
        guide: ParsedGuide,
        last_cast: HashMap<i64, Instant>,
        recent_actions: Vec<String>,
    ) -> PlannerFuture;

    fn plan_loot(&self, state: StateSnapshot, guide: ParsedGuide) -> PlannerFuture;
}

impl PureAiPlanner for OllamaClient {
    fn plan_combat(
        &self,
        state: StateSnapshot,
        guide: ParsedGuide,
        last_cast: HashMap<i64, Instant>,
        recent_actions: Vec<String>,
    ) -> PlannerFuture {
        let client = self.clone();
        Box::pin(async move {
            client
                .query_combat(&state, &guide, &last_cast, &recent_actions, Instant::now())
                .await
        })
    }

    fn plan_loot(&self, state: StateSnapshot, guide: ParsedGuide) -> PlannerFuture {
        let client = self.clone();
        Box::pin(async move { client.query_loot(&state, &guide).await })
    }
}

pub type SendFuture = Pin<Box<dyn Future<Output = anyhow::Result<()>> + Send>>;

pub trait FrameSink: Send + Sync + 'static {
    fn send_msg(&self, msg: OutboundMessage) -> SendFuture;
}

impl FrameSink for PipeWriter {
    fn send_msg(&self, msg: OutboundMessage) -> SendFuture {
        let writer = self.clone();
        Box::pin(async move { writer.send(&msg).await })
    }
}

#[derive(Default)]
pub struct WorkerState {
    pub latest_state: Option<StateSnapshot>,
    pub last_cast: HashMap<i64, Instant>,
    pub recent_actions: Vec<String>,
    pub blocked_until: HashMap<i64, Instant>,
    pub recent_loot_until: HashMap<i64, Instant>,
    pub current_mode: String,
    pub latest_mode_seq: u64,
}

/// Latest-state async Pure AI worker for both COMBAT and LOOT snapshots.
pub struct BrainWorker {
    shared: Arc<Mutex<WorkerState>>,
    notify: Arc<Notify>,
    stop: Arc<AtomicBool>,
    handle: Mutex<Option<JoinHandle<()>>>,
}

impl BrainWorker {
    pub fn start(
        sink: Arc<dyn FrameSink>,
        guides: Arc<GuideManager>,
        planner: Arc<dyn PureAiPlanner>,
    ) -> Self {
        let shared = Arc::new(Mutex::new(WorkerState::default()));
        let notify = Arc::new(Notify::new());
        let stop = Arc::new(AtomicBool::new(false));

        let shared_w = Arc::clone(&shared);
        let notify_w = Arc::clone(&notify);
        let stop_w = Arc::clone(&stop);

        let handle = tokio::spawn(async move {
            Self::worker_loop(shared_w, notify_w, stop_w, sink, guides, planner).await;
        });

        Self {
            shared,
            notify,
            stop,
            handle: Mutex::new(Some(handle)),
        }
    }

    /// Synchronize mode transitions so in-flight LLM commands from a previous mode are dropped cleanly.
    pub fn sync_mode(&self, mode: &str, seq: u64) {
        let mut guard = self.shared.lock().expect("worker mutex");
        if guard.current_mode != mode {
            guard.current_mode = mode.to_string();
            guard.latest_mode_seq = seq;
            guard.latest_state = None;
        }
    }

    pub fn submit(&self, state: StateSnapshot) {
        {
            let mut guard = self.shared.lock().expect("worker mutex");
            guard.current_mode = state.mode.clone();
            guard.latest_state = Some(state);
        }
        self.notify.notify_one();
    }

    pub fn record_cast_result(&self, msg: &CastResult) {
        if msg.ok {
            if let Some(ab_id) = msg.ability_id {
                let mut guard = self.shared.lock().expect("worker mutex");
                guard.last_cast.insert(ab_id, Instant::now());
                println!("[Cast] OK ability={ab_id}");
            }
        } else {
            if let Some(ab_id) = msg.ability_id {
                let mut guard = self.shared.lock().expect("worker mutex");
                guard
                    .blocked_until
                    .insert(ab_id, Instant::now() + Duration::from_secs(3));
            }
            println!(
                "[Cast] FAIL ability={:?} err={:?} (blocked 3s)",
                msg.ability_id, msg.err
            );
        }
    }

    pub async fn stop(&self) {
        self.stop.store(true, Ordering::SeqCst);
        self.notify.notify_one();
        let handle = self.handle.lock().expect("handle mutex").take();
        if let Some(h) = handle {
            let _ = h.await;
        }
    }

    #[cfg(test)]
    pub fn has_last_cast(&self, ability_id: i64) -> bool {
        self.shared
            .lock()
            .expect("worker mutex")
            .last_cast
            .contains_key(&ability_id)
    }

    fn format_recent_action(cmd: &TacticalCommand, abilities_by_id: &HashMap<i64, String>) -> String {
        match cmd.action.as_str() {
            "cast_ability" => {
                if let Some(id) = cmd.ability_id {
                    if let Some(name) = abilities_by_id.get(&id) {
                        return format!("cast:{name}");
                    }
                    return format!("cast:{id}");
                }
                "cast".to_string()
            }
            "attack" => match cmd.target_id {
                Some(tid) => format!("attack:{tid}"),
                None => "attack".to_string(),
            },
            other => other.to_string(),
        }
    }

    async fn worker_loop(
        shared: Arc<Mutex<WorkerState>>,
        notify: Arc<Notify>,
        stop: Arc<AtomicBool>,
        sink: Arc<dyn FrameSink>,
        guides: Arc<GuideManager>,
        planner: Arc<dyn PureAiPlanner>,
    ) {
        loop {
            if stop.load(Ordering::SeqCst) {
                break;
            }
            let _ = tokio::time::timeout(Duration::from_millis(500), notify.notified()).await;
            if stop.load(Ordering::SeqCst) {
                break;
            }

            let (state_opt, last_cast_snap, recent_snap, blocked, recent_loot) = {
                let mut guard = shared.lock().expect("worker mutex");
                let state_opt = guard.latest_state.take();
                let now = Instant::now();
                let blocked: HashSet<i64> = guard
                    .blocked_until
                    .iter()
                    .filter_map(|(&k, &until)| (until > now).then_some(k))
                    .collect();
                let recent_loot: HashSet<i64> = guard
                    .recent_loot_until
                    .iter()
                    .filter_map(|(&k, &until)| (until > now).then_some(k))
                    .collect();
                (
                    state_opt,
                    guard.last_cast.clone(),
                    guard.recent_actions.clone(),
                    blocked,
                    recent_loot,
                )
            };

            let Some(mut state) = state_opt else {
                continue;
            };

            let state_mode = state.mode.clone();
            let seq = state.seq;
            let abilities_by_id: HashMap<i64, String> = state
                .abilities
                .iter()
                .map(|a| (a.id, a.name.clone()))
                .collect();

            if state_mode == "COMBAT" && !blocked.is_empty() {
                state.abilities.retain(|a| !blocked.contains(&a.id));
            }

            let mut queried_loot_ids: Vec<i64> = Vec::new();
            if state_mode == "LOOT" {
                if !recent_loot.is_empty() {
                    state.items.retain(|it| !recent_loot.contains(&it.id));
                }
                if state.items.is_empty() {
                    continue;
                }
                queried_loot_ids = state.items.iter().map(|it| it.id).collect();
            }

            let guide = guides.get_guide(&state.hero.class);
            let t0 = Instant::now();

            let (cmd, debug_info) = if state_mode == "LOOT" {
                match planner.plan_loot(state, guide).await {
                    Ok(res) => res,
                    Err(exc) => {
                        eprintln!("[AI LOOT err] {exc:#}");
                        (TacticalCommand::hold(seq, 1.2, "Loot fallback (Err)"), String::new())
                    }
                }
            } else {
                match planner
                    .plan_combat(state, guide, last_cast_snap, recent_snap)
                    .await
                {
                    Ok(res) => res,
                    Err(exc) => {
                        eprintln!("[AI COMBAT err] {exc:#}");
                        (TacticalCommand::hold(seq, 1.2, "Combat fallback (Err)"), String::new())
                    }
                }
            };

            let is_stale = {
                let guard = shared.lock().expect("worker mutex");
                state_mode != guard.current_mode || cmd.seq < guard.latest_mode_seq
            };
            if is_stale {
                continue;
            }

            if state_mode == "COMBAT" {
                let entry = Self::format_recent_action(&cmd, &abilities_by_id);
                let mut guard = shared.lock().expect("worker mutex");
                guard.recent_actions.push(entry);
                if guard.recent_actions.len() > 3 {
                    guard.recent_actions.remove(0);
                }
            }

            if !debug_info.is_empty() {
                let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
                if state_mode == "LOOT" {
                    println!(
                        "[AI LOOT {:5.0}ms] seq={} ({}) | {} item={:?} | {}",
                        elapsed_ms, cmd.seq, debug_info, cmd.action, cmd.item_id, cmd.reason
                    );
                } else {
                    println!(
                        "[AI COMBAT {:5.0}ms] seq={} ({}) | {} target={:?} ability={:?} | {}",
                        elapsed_ms,
                        cmd.seq,
                        debug_info,
                        cmd.action,
                        cmd.target_id,
                        cmd.ability_id,
                        cmd.reason
                    );
                }
            }

            let cast_ab = (cmd.action == "cast_ability")
                .then_some(cmd.ability_id)
                .flatten();
            let sent_action = cmd.action.clone();
            let sent_item_id = cmd.item_id;

            if sink.send_msg(OutboundMessage::Command(cmd)).await.is_err() {
                break;
            }

            if let Some(ab_id) = cast_ab {
                let mut guard = shared.lock().expect("worker mutex");
                guard.last_cast.insert(ab_id, Instant::now());
            }

            if state_mode == "LOOT" {
                let mut guard = shared.lock().expect("worker mutex");
                let until = Instant::now() + Duration::from_secs(4);
                if sent_action == "pickup"
                    && let Some(item_id) = sent_item_id
                {
                    guard.recent_loot_until.insert(item_id, until);
                } else if sent_action == "hold" {
                    for item_id in queried_loot_ids {
                        guard.recent_loot_until.insert(item_id, until);
                    }
                }
            }
        }
    }
}

/// Process incoming snapshots in Pure AI mode (no fast-path, all COMBAT and LOOT go to LLM).
pub async fn handle_client<R: AsyncRead + Unpin>(
    mut reader: R,
    sink: Arc<dyn FrameSink>,
    guides: Arc<GuideManager>,
    planner: Arc<dyn PureAiPlanner>,
) {
    let worker = BrainWorker::start(Arc::clone(&sink), Arc::clone(&guides), planner);
    let mut logged_class: Option<String> = None;
    let mut last_sent_kite: Option<KiteConfig> = None;

    loop {
        let msg = match read_frame(&mut reader).await {
            Ok(Some(m)) => m,
            Ok(None) => continue,
            Err(err) => {
                if is_disconnect_error(&err) {
                    println!("[sacred-ai-brain] Client disconnected. Waiting for reconnect...");
                } else {
                    eprintln!("[sacred-ai-brain] Pipe error: {err}");
                }
                break;
            }
        };

        let state = match msg {
            InboundMessage::CastResult(cr) => {
                worker.record_cast_result(&cr);
                continue;
            }
            InboundMessage::Unknown(_) => continue,
            InboundMessage::State(s) => s,
        };

        worker.sync_mode(&state.mode, state.seq);

        if !state.abilities.is_empty()
            && logged_class.as_deref() != Some(state.hero.class.as_str())
        {
            logged_class = Some(state.hero.class.clone());
            let summary: Vec<String> = state
                .abilities
                .iter()
                .map(|a| format!("{}={}", a.id, a.name))
                .collect();
            println!(
                "[Hero] class='{}' | Abilities ({}): {}",
                state.hero.class,
                state.abilities.len(),
                summary.join(", ")
            );
        }

        let guide = guides.get_guide(&state.hero.class);
        if last_sent_kite.as_ref() != Some(&guide.kite) {
            last_sent_kite = Some(guide.kite.clone());
            if sink
                .send_msg(OutboundMessage::GuideConfig(GuideConfigMessage::new(
                    guide.kite.clone(),
                )))
                .await
                .is_err()
            {
                break;
            }
        }

        if state.mode == "LOOT" && !state.items.is_empty() {
            worker.submit(state);
            continue;
        }

        if state.mode == "COMBAT" && !state.enemies.is_empty() {
            let hero_action = state.hero.action.to_lowercase();
            if hero_action == "ability" || hero_action == "busy" || state.hero.kiting {
                continue;
            }
            worker.submit(state);
            continue;
        }

        let standby = TacticalCommand::hold(state.seq, 1.0, format!("Standby ({})", state.mode));
        if sink
            .send_msg(OutboundMessage::Command(standby))
            .await
            .is_err()
        {
            break;
        }
    }

    worker.stop().await;
}
