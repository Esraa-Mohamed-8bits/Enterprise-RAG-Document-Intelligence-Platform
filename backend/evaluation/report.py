"""Render docs/evaluation-report.md from stored result files.

    python -m evaluation.report evaluation/results/*.json --out ../docs/evaluation-report.md

Only the block between the GENERATED markers is replaced; hand-written analysis
outside the markers is preserved. Every number in the block comes from a result file.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

BEGIN = "<!-- BEGIN GENERATED: python -m evaluation.report -->"
END = "<!-- END GENERATED -->"


def _ci(metric: dict[str, float]) -> str:
    return f"{metric['mean']:.3f} [{metric['low']:.3f}, {metric['high']:.3f}]"


def _diff(cmp: dict[str, float]) -> str:
    marker = " *" if cmp["p_value"] < 0.05 else ""
    return f"{cmp['diff']:+.3f} [{cmp['low']:+.3f}, {cmp['high']:+.3f}], p={cmp['p_value']:.3f}{marker}"


def render_result(result: dict[str, Any], source: str) -> str:
    env = result["environment"]
    ds = result["dataset"]
    lines = [
        f"### {result['experiment']} — `{result['split']}` split",
        "",
        result.get("description", ""),
        "",
        f"- Result file: `{source}`",
        f"- Dataset: {ds['name']} {ds['version']} (hash `{ds['hash']}`), {ds['questions']} questions, {ds['answerable']} answerable",
        f"- Code: git `{result['git']['sha'][:10]}`{' (uncommitted changes)' if result['git']['dirty'] else ''}; run {result['started_at'][:19]}Z",
        f"- Machine: {env['cpu']}, {env['cpus']} CPUs, Python {env['python']}; "
        + ", ".join(f"{k} {v}" for k, v in env["libraries"].items()),
        "",
        "| Run | Recall@1 | Recall@5 | Recall@10 | MRR@10 | nDCG@10 | p50 latency |",
        "|---|---|---|---|---|---|---|",
    ]
    for run in result["runs"]:
        m = run["summary"]["metrics"]
        lines.append(
            f"| {run['spec']['name']} | {m['recall@1']['mean']:.3f} | {_ci(m['recall@5'])} | {m['recall@10']['mean']:.3f} "
            f"| {_ci(m['mrr@10'])} | {_ci(m['ndcg@10'])} | {run['summary']['latency_ms']['p50']:.0f} ms |"
        )
    lines += ["", "Means with 95 % bootstrap intervals in brackets.", ""]
    if result["comparisons"]:
        lines += [
            f"Paired differences against **{result['baseline']}** (same questions; 95 % bootstrap interval; "
            "two-sided sign-flip permutation p-value; `*` = p < 0.05, uncorrected for multiple comparisons):",
            "",
            "| Run | Δ Recall@5 | Δ MRR@10 | Δ nDCG@10 |",
            "|---|---|---|---|",
        ]
        for name, cmp in result["comparisons"].items():
            lines.append(
                f"| {name} | {_diff(cmp['recall@5'])} | {_diff(cmp['mrr@10'])} | {_diff(cmp['ndcg@10'])} |"
            )
        lines.append("")
    baseline = next(r for r in result["runs"] if r["spec"]["name"] == result["baseline"])
    lines += [
        f"Per category for **{result['baseline']}** (small n: read as indicative only):",
        "",
        "| Category | n | Recall@5 | MRR@10 | nDCG@10 |",
        "|---|---|---|---|---|",
    ]
    for cat, values in baseline["summary"]["by_category"].items():
        lines.append(
            f"| {cat} | {values['n']} | {values['recall@5']:.3f} | {values['mrr@10']:.3f} | {values['ndcg@10']:.3f} |"
        )
    lines.append("")
    gold = baseline["gold_location"]
    lines.append(
        f"Gold evidence located in the indexed text: {gold['exact']} exactly, {gold['fuzzy']} by fuzzy matching, {gold['unlocatable']} not found (excluded)."
    )
    abst = [
        (r["spec"]["name"], r["summary"]["abstention"])
        for r in result["runs"]
        if "abstention" in r["summary"]
    ]
    if abst:
        lines += [
            "",
            "Separating answerable from unanswerable questions by the top retrieval score "
            "(the signal a sufficiency gate would use; rerank logit when reranking, fused score otherwise):",
            "",
            "| Run | AUC | Best threshold | Balanced accuracy | n (ans / unans) |",
            "|---|---|---|---|---|",
        ]
        for name, a in abst:
            lines.append(
                f"| {name} | {a['auc']:.3f} | {a['best_threshold']:.4g} | {a['balanced_accuracy']:.3f} | {a['n_answerable']} / {a['n_unanswerable']} |"
            )
    lines.append("")
    return "\n".join(lines)


def render(paths: list[Path]) -> str:
    latest: dict[tuple[str, str], tuple[Path, dict[str, Any]]] = {}
    for path in sorted(paths):
        data = json.loads(path.read_text())
        latest[(data["experiment"], data["split"])] = (path, data)  # later files win
    blocks = [render_result(data, path.name) for _, (path, data) in sorted(latest.items())]
    return "\n".join([BEGIN, "", *blocks, END])


def write(out: Path, generated: str) -> None:
    if out.exists() and BEGIN in out.read_text():
        text = out.read_text()
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1] if END in rest else ""
        out.write_text(head + generated + tail)
    else:
        out.write_text("# Evaluation Report\n\n" + generated + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m evaluation.report")
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    write(args.out, render(args.results))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
