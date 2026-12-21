"""
Evals: small fixture repos with hidden tests, run through the real harness.

    make evals MODEL=<openrouter id>[,<id>...]
    uv run python evals/run.py --model <id> [--task <name>]

Each task in evals/tasks/<name>/ has:

  task.md   the prompt the agent gets
  repo/     copied into a fresh sandbox at /workspace
  hidden/   check_*.py unittest files the agent never sees, copied in after it
            finishes; the task passes when they all pass

The agent runs the same `AgentLoop`, provider and code tools as a session, in a
Docker sandbox with no network. Needs Docker, the sandbox image (`make
sandbox-image`) and OPENROUTER_API_KEY (read from the repo-root .env like the
runner's settings). Prints pass rate, turns, tokens and cost per model.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
from harness import AgentLoop, LoopLimits, ModelCatalog, OpenRouterProvider, system_prompt
from harness.testing import MemorySink
from harness.tools import (
    BashTool,
    EditTool,
    GlobTool,
    GrepTool,
    ReadTool,
    ToolContext,
    ToolRegistry,
    WriteTool,
)
from runner.config import RunnerSettings
from sandbox import SandboxSpec
from sandbox.docker import DockerConfig, DockerProvider

TASKS_DIR = Path(__file__).resolve().parent / "tasks"
INSTRUCTIONS = (
    "This is an evaluation. There is no git remote: don't commit or open a pull request. "
    "Make the change, check it, and stop."
)
CHECK = "python -m unittest discover -p 'check_*.py'"


@dataclass
class Result:
    task: str
    passed: bool
    turns: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    seconds: float
    note: str = ""


async def run_task(
    task_dir: Path,
    model: str,
    provider: OpenRouterProvider,
    catalog: ModelCatalog,
    sandboxes: DockerProvider,
    limits: LoopLimits,
) -> Result:
    started = time.monotonic()
    box = await sandboxes.create(
        SandboxSpec(session_id=f"eval-{uuid.uuid4().hex[:10]}", network_mode="none")
    )
    try:
        repo = task_dir / "repo"
        for path in sorted(p for p in repo.rglob("*") if p.is_file()):
            await box.write(path.relative_to(repo).as_posix(), path.read_bytes())

        tools = ToolRegistry(
            [BashTool(), ReadTool(), WriteTool(), EditTool(), GlobTool(), GrepTool()]
        )
        ctx = ToolContext(
            session_id=uuid.uuid4(), user_id=uuid.uuid4(), project_id=uuid.uuid4(), sandbox=box
        )
        sink = MemorySink(session_id=box.id)
        sink.user((task_dir / "task.md").read_text(encoding="utf-8"))
        info = await catalog.info(model)
        loop = AgentLoop(
            provider=provider,
            sink=sink,
            tools=tools,
            tool_context=ctx,
            model=model,
            system_prompt=system_prompt(
                tools=tools.names(),
                repo=f"evals/{task_dir.name}",
                branch="eval",
                project_instructions=INSTRUCTIONS,
            ),
            history=sink.events,
            limits=limits,
            context_window=info.context_length,
        )
        note = ""
        try:
            outcome = await loop.run(asyncio.Event())
            if outcome.reason != "done":
                note = outcome.reason
        except Exception as exc:  # a provider error fails the task, not the suite
            note = f"error: {exc}"[:80]

        for path in sorted((task_dir / "hidden").glob("*.py")):
            await box.write(path.name, path.read_bytes())
        check = await box.exec(CHECK, timeout=120)
        return Result(
            task=task_dir.name,
            passed=check.ok,
            turns=loop.turns,
            input_tokens=loop.usage.input_tokens,
            output_tokens=loop.usage.output_tokens,
            cost_usd=loop.usage.cost_usd,
            seconds=time.monotonic() - started,
            note=note,
        )
    finally:
        await sandboxes.destroy(box.id)


def report(model: str, results: list[Result]) -> None:
    print(f"\n{model}")
    print(
        f"  {'task':<24}{'pass':<6}{'turns':>6}{'in tok':>10}{'out tok':>9}"
        f"{'cost':>10}{'secs':>7}"
    )
    for r in results:
        print(
            f"  {r.task:<24}{'yes' if r.passed else 'NO':<6}{r.turns:>6}{r.input_tokens:>10}"
            f"{r.output_tokens:>9}{r.cost_usd:>10.4f}{r.seconds:>7.0f}  {r.note}"
        )
    passed = sum(r.passed for r in results)
    n = len(results) or 1
    tokens_in = sum(r.input_tokens for r in results)
    tokens_out = sum(r.output_tokens for r in results)
    print(
        f"  pass rate {passed}/{len(results)} ({100 * passed / n:.0f}%)  "
        f"avg turns {sum(r.turns for r in results) / n:.1f}  "
        f"tokens {tokens_in}/{tokens_out}  cost ${sum(r.cost_usd for r in results):.4f}"
    )


async def main() -> int:
    parser = argparse.ArgumentParser(description="Run the eval suite.")
    parser.add_argument("--model", default="", help="OpenRouter model id(s), comma-separated")
    parser.add_argument("--task", action="append", default=[], help="Only these tasks")
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--max-cost", type=float, default=1.0, help="USD per task")
    args = parser.parse_args()

    settings = RunnerSettings()
    if not settings.openrouter_api_key:
        print("OPENROUTER_API_KEY is not set", file=sys.stderr)
        return 2
    models = [m.strip() for m in (args.model or settings.model_main).split(",") if m.strip()]
    tasks = sorted(p for p in TASKS_DIR.iterdir() if (p / "task.md").is_file())
    if args.task:
        tasks = [t for t in tasks if t.name in args.task]
    if not tasks:
        print("no tasks matched", file=sys.stderr)
        return 2

    limits = LoopLimits(max_turns=args.max_turns, max_cost_usd=args.max_cost, max_seconds=900)
    sandboxes = DockerProvider(
        DockerConfig(
            image=settings.sandbox_image,
            cpus=settings.sandbox_cpus,
            memory=settings.sandbox_memory,
            pids=settings.sandbox_pids,
        )
    )
    async with httpx.AsyncClient(timeout=30) as http:
        provider = OpenRouterProvider(
            settings.openrouter_api_key, base_url=settings.openrouter_base_url
        )
        catalog = ModelCatalog(base_url=settings.openrouter_base_url, client=http)
        all_passed = True
        for model in models:
            results = []
            for task in tasks:
                print(f"{model}: {task.name} ...", flush=True)
                results.append(await run_task(task, model, provider, catalog, sandboxes, limits))
            report(model, results)
            all_passed = all_passed and all(r.passed for r in results)
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
