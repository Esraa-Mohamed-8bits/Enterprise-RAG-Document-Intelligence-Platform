"""Run an evaluation experiment and store the results as JSON.

    python -m evaluation.run evaluation/experiments/retrieval-strategies.toml --split dev
    python -m evaluation.run --drop-indexes          # remove every eval-* org and collection

Needs the usual NEXA_* settings (PostgreSQL migrated to head, Qdrant) and network
access to download models on first use. Results are written to evaluation/results/
and are the only source for docs/evaluation-report.md (see evaluation.report).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import platform
import subprocess
import tomllib
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.engine import to_async_dsn
from app.db.session import make_session_factory
from evaluation.dataset import load_dataset
from evaluation.indexing import IngestVariant, drop_all_eval_indexes, ensure_indexed
from evaluation.render import render_corpus
from evaluation.retrieval import RetrievalSpec, compare_runs, questions_for, run_spec

BACKEND = Path(__file__).resolve().parents[1]


def _git() -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=BACKEND, capture_output=True, text=True, check=False
        ).stdout.strip()

    return {
        "sha": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain", "--", "app", "evaluation")),
    }


def _environment() -> dict[str, Any]:
    libs = {}
    for name in ("fastembed", "onnxruntime", "qdrant-client", "pypdf", "pytesseract"):
        try:
            libs[name] = version(name)
        except Exception:  # noqa: S112
            continue
    cpu = platform.processor() or platform.machine()
    with contextlib.suppress(OSError, StopIteration):
        cpu = next(
            line.split(":", 1)[1].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        )
    return {
        "cpu": cpu,
        "cpus": os.cpu_count(),
        "python": platform.python_version(),
        "libraries": libs,
    }


def _specs(experiment: dict[str, Any]) -> list[RetrievalSpec]:
    defaults_ingest = experiment.get("defaults", {}).get("ingest", {})
    defaults_retrieval = experiment.get("defaults", {}).get("retrieval", {})
    specs = []
    for run in experiment["runs"]:
        ingest = IngestVariant(**{**defaults_ingest, **run.get("ingest", {})})
        specs.append(
            RetrievalSpec(
                name=run["name"],
                ingest=ingest,
                **{**defaults_retrieval, **run.get("retrieval", {})},
            )
        )
    return specs


async def run_experiment(path: Path, split: str, workdir: Path, out_dir: Path) -> Path:
    experiment = tomllib.loads(path.read_text())
    dataset = load_dataset(BACKEND / experiment["dataset"])
    questions = questions_for(dataset, split)
    files = render_corpus(dataset, workdir / "rendered" / dataset.content_hash)
    settings = get_settings()
    engine = create_async_engine(to_async_dsn(settings.database_url.get_secret_value()))
    factory = make_session_factory(engine)
    started = datetime.now(UTC)
    # Provenance is captured before running: code committed while a run is in
    # progress must not be attributed to it.
    git_info = _git()
    print(
        f"{experiment['name']}: {len(questions)} questions ({split}), dataset {dataset.name}/{dataset.version} {dataset.content_hash}"
    )
    runs = []
    try:
        for spec in _specs(experiment):
            print(f"- {spec.name}")
            corpus = await ensure_indexed(
                factory, settings, dataset, files, spec.ingest, workdir, log=print
            )
            result = await run_spec(spec, corpus, questions, factory)
            m = result["summary"]["metrics"]
            print(
                f"  recall@5={m['recall@5']['mean']:.3f} mrr@10={m['mrr@10']['mean']:.3f} ndcg@10={m['ndcg@10']['mean']:.3f} "
                f"p50={result['summary']['latency_ms']['p50']:.0f}ms gold={result['gold_location']}"
            )
            runs.append(result)
    finally:
        await engine.dispose()

    baseline_name = experiment.get("baseline", runs[0]["spec"]["name"])
    baseline = next(r for r in runs if r["spec"]["name"] == baseline_name)
    comparisons = {r["spec"]["name"]: compare_runs(baseline, r) for r in runs if r is not baseline}
    payload = {
        "experiment": experiment["name"],
        "description": experiment.get("description", ""),
        "split": split,
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "hash": dataset.content_hash,
            "questions": len(questions),
            "answerable": sum(q.answerable for q in questions),
        },
        "git": git_info,
        "environment": _environment(),
        "baseline": baseline_name,
        "runs": runs,
        "comparisons": comparisons,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{experiment['name']}-{split}-{started.strftime('%Y%m%dT%H%M%SZ')}.json"
    target.write_text(json.dumps(payload, indent=1, default=str))
    print(f"results: {target}")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evaluation.run")
    parser.add_argument("experiment", nargs="?", type=Path)
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--workdir", type=Path, default=BACKEND / ".eval-work")
    parser.add_argument("--out", type=Path, default=BACKEND / "evaluation" / "results")
    parser.add_argument("--drop-indexes", action="store_true")
    args = parser.parse_args()
    configure_logging("WARNING", json_logs=False)
    if args.drop_indexes:
        settings = get_settings()
        engine = create_async_engine(to_async_dsn(settings.database_url.get_secret_value()))
        print(
            f"dropped {asyncio.run(drop_all_eval_indexes(make_session_factory(engine), settings))} eval organisations"
        )
        return
    if args.experiment is None:
        parser.error("an experiment file is required")
    asyncio.run(run_experiment(args.experiment, args.split, args.workdir, args.out))


if __name__ == "__main__":
    main()
