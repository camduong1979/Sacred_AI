"""Unified CLI entrypoint for Sacred AI Brain (brain, echo, bench, replay)."""

import argparse
import sys

from .llm_client import DEFAULT_MODEL, default_url_for_backend
from .pipe_io import PIPE_NAME
from .recorder import evaluate_session, format_evaluation_report
from .server import run_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Sacred AI Co-pilot Brain Server (Smart Hybrid)")
    parser.add_argument("--mode", choices=("brain", "echo", "bench"), default="brain", help="Server mode")
    parser.add_argument("--backend", choices=("ollama", "openai", "none"), default="ollama", help="Local LLM backend")
    parser.add_argument("--no-llm", action="store_true", help="Run in Pure Rule mode without HTTP LLM calls")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Local model name")
    parser.add_argument("--url", default=None, help="LLM chat API URL")
    parser.add_argument("--pipe", default=PIPE_NAME, help="Named Pipe path")
    parser.add_argument("--record", default=None, help="Record session events to JSONL file")
    parser.add_argument("--replay", default=None, help="Evaluate an existing recorded JSONL session and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.replay:
        stats = evaluate_session(args.replay)
        print(format_evaluation_report(stats))
        return 0

    if args.mode == "echo":
        import pipe_echo_server
        pipe_echo_server.run_server()
        return 0

    if args.mode == "bench":
        import bench_hold_server
        bench_hold_server.run_server()
        return 0

    backend = "none" if args.no_llm else args.backend
    url = args.url or default_url_for_backend(backend)
    try:
        run_server(
            url=url,
            model=args.model,
            backend=backend,
            pipe_name=args.pipe,
            record_path=args.record,
        )
    except KeyboardInterrupt:
        print("\n[sacred-ai-brain] Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
