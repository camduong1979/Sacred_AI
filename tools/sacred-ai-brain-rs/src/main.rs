mod config;
mod guide;
mod harness;
mod llm;
mod pipe;
mod planner;
mod protocol;

#[cfg(test)]
mod tests;

use std::sync::Arc;

use anyhow::{Context, Result};
use clap::Parser;

use crate::config::CliArgs;
use crate::guide::GuideManager;
use crate::harness::{FrameSink, PureAiPlanner, handle_client};
use crate::llm::OllamaClient;
use crate::pipe::{PipeWriter, create_pipe_server};

async fn run_server(args: CliArgs) -> Result<()> {
    let guides_dir = args.resolve_guides_dir();
    let guides = Arc::new(GuideManager::new(&guides_dir));

    println!(
        "[sacred-ai-brain] Pure AI Rust Harness | Guides={}",
        guides.guides_dir().display()
    );
    println!(
        "[sacred-ai-brain] Model={} | Ollama={}",
        args.model, args.url
    );

    let client = OllamaClient::new(&args.url, &args.model)?;
    client.warmup().await;
    let planner: Arc<dyn PureAiPlanner> = Arc::new(client);

    println!("[sacred-ai-brain] Listening on {} ...", args.pipe);

    loop {
        let server = create_pipe_server(&args.pipe)
            .with_context(|| format!("create named pipe {}", args.pipe))?;

        tokio::select! {
            _ = tokio::signal::ctrl_c() => {
                println!("\n[sacred-ai-brain] Stopped.");
                break;
            }
            conn_res = server.connect() => {
                match conn_res {
                    Ok(()) => {
                        println!("[sacred-ai-brain] Sacred.exe connected.");
                        let (reader, writer) = PipeWriter::split_pipe(server);
                        let sink: Arc<dyn FrameSink> = Arc::new(writer);

                        tokio::select! {
                            _ = tokio::signal::ctrl_c() => {
                                println!("\n[sacred-ai-brain] Stopped.");
                                break;
                            }
                            _ = handle_client(
                                reader,
                                sink,
                                Arc::clone(&guides),
                                Arc::clone(&planner),
                            ) => {}
                        }
                    }
                    Err(err) => {
                        eprintln!("[sacred-ai-brain] ConnectNamedPipe error: {err}");
                    }
                }
            }
        }
    }

    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let args = CliArgs::parse();
    run_server(args).await
}
