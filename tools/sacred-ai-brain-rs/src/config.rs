use std::path::PathBuf;

use clap::Parser;

pub const DEFAULT_PIPE_NAME: &str = r"\\.\pipe\sacred_ai";
pub const DEFAULT_MODEL: &str = "qwen2.5:1.5b-instruct";
pub const DEFAULT_OLLAMA_URL: &str = "http://127.0.0.1:11434/api/chat";

/// CLI options for the Sacred AI Co-pilot Pure AI Rust Harness.
#[derive(Debug, Clone, Parser)]
#[command(name = "sacred-ai-brain", about = "Sacred AI Co-pilot Pure AI Rust Harness")]
pub struct CliArgs {
    /// Ollama model name used for combat and loot decisions.
    #[arg(long, default_value = DEFAULT_MODEL)]
    pub model: String,

    /// Ollama /api/chat endpoint URL.
    #[arg(long, default_value = DEFAULT_OLLAMA_URL)]
    pub url: String,

    /// Directory containing <hero_class>.md build guides.
    #[arg(long)]
    pub guides_dir: Option<PathBuf>,

    /// Windows Named Pipe path.
    #[arg(long, default_value = DEFAULT_PIPE_NAME)]
    pub pipe: String,
}

impl CliArgs {
    /// Resolve the guides directory, preferring the Rust project's `guides/` folder.
    pub fn resolve_guides_dir(&self) -> PathBuf {
        if let Some(dir) = &self.guides_dir {
            return dir.clone();
        }
        let local = PathBuf::from("guides");
        if local.is_dir() {
            return local;
        }
        if let Ok(exe) = std::env::current_exe()
            && let Some(exe_dir) = exe.parent()
        {
            let beside_exe = exe_dir.join("guides");
            if beside_exe.is_dir() {
                return beside_exe;
            }
        }
        let repo_rust_guides = PathBuf::from("tools/sacred-ai-brain-rs/guides");
        if repo_rust_guides.is_dir() {
            return repo_rust_guides;
        }
        if let Ok(exe) = std::env::current_exe()
            && let Some(exe_dir) = exe.parent()
            && let Some(target_dir) = exe_dir.parent()
            && let Some(crate_dir) = target_dir.parent()
        {
            let crate_guides = crate_dir.join("guides");
            if crate_guides.is_dir() {
                return crate_guides;
            }
        }
        let sibling = PathBuf::from("../sacred-ai-brain/guides");
        if sibling.is_dir() {
            return sibling;
        }
        let repo_py_guides = PathBuf::from("tools/sacred-ai-brain/guides");
        if repo_py_guides.is_dir() {
            return repo_py_guides;
        }
        local
    }
}
