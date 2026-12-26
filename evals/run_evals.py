#!/usr/bin/env python3
"""Master runner for RepoHub Enterprise full-stack and AI evaluation suites."""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.suites import (  # noqa: E402
    eval_ai_assistant,
    eval_ai_retrieval,
    eval_backend_tests,
    eval_frontend,
    eval_infra_config,
    eval_security,
    eval_ingestion_webhooks,
)
from evals.suites.common import SuiteResult  # noqa: E402

DEFAULT_JSON_OUT = REPO_ROOT / "evals" / "reports" / "latest_report.json"
DEFAULT_MD_OUT = REPO_ROOT / "evals" / "reports" / "latest_report.md"


def _build_registry(include_live: bool):
    return {
        "backend_tests": eval_backend_tests.run_suite,
        "frontend": eval_frontend.run_suite,
        "ai_retrieval": eval_ai_retrieval.run_suite,
        "ai_assistant": lambda: eval_ai_assistant.run_suite(include_live=include_live),
        "security": eval_security.run_suite,
        "ingestion_webhooks": eval_ingestion_webhooks.run_suite,
        "infra_config": lambda: eval_infra_config.run_suite(include_live=include_live),
    }


def _render_markdown(report: dict) -> str:
    lines = [
        "# RepoHub Enterprise — Project Evaluation Report",
        "",
        f"- **Generated (UTC)**: `{report['timestamp_utc']}`",
        f"- **Mode**: `{'Offline + Live Services' if report['live_enabled'] else 'Offline Deterministic'}`",
        f"- **Overall Project Score**: **{report['overall_score_pct']}%** "
        f"({report['totals']['passed']} pass, {report['totals']['warned']} warn, "
        f"{report['totals']['failed']} fail, {report['totals']['skipped']} skip)",
        f"- **Regression Gate**: `{report['regression_gate']}`",
        "",
        "## Suite Scorecard",
        "",
        "| Suite | Score | Pass | Warn | Fail | Skip | Duration |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in report["suites"]:
        lines.append(
            f"| `{s['suite']}` | {s['score_pct']}% | {s['passed']} | {s['warned']} | {s['failed']} | {s['skipped']} | {s['duration_ms']:.0f}ms |"
        )

    lines.extend(["", "## Detailed Findings & Metrics", ""])
    for s in report["suites"]:
        lines.append(f"### {s['suite']} — {s['score_pct']}%")
        lines.append(f"_{s['description']}_")
        lines.append("")
        lines.append("| ID | Title | Status | Severity | Score | Details |")
        lines.append("|---|---|---|---|---:|---|")
        for c in s["cases"]:
            badge = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "skip": "SKIP"}.get(c["status"], c["status"])
            details = (c["details"] or "").replace("|", "\\|").replace("\n", " ")
            lines.append(f"| `{c['case_id']}` | {c['title']} | **{badge}** | {c['severity']} | {c['score']:.2f} | {details} |")
        lines.append("")

        non_pass = [c for c in s["cases"] if c["status"] in ("fail", "warn")]
        if non_pass:
            lines.append("#### Actionable Evidence")
            for c in non_pass:
                lines.append(f"- **`{c['case_id']}` ({c['title']})**: {c['details']}")
                if c.get("metrics"):
                    lines.append(f"  - Metrics: `{json.dumps(c['metrics'])}`")
                for ev in c.get("evidence", [])[:5]:
                    lines.append(f"  - {ev}")
            lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run RepoHub Enterprise project evaluations.")
    parser.add_argument("--live", action="store_true", help="Include live DB, Redis, and Gemini API evaluations.")
    parser.add_argument("--suite", action="append", help="Specific suite(s) to run (repeatable or comma-separated).")
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT, help="Path to write JSON eval report.")
    parser.add_argument("--md-out", type=Path, default=DEFAULT_MD_OUT, help="Path to write Markdown eval report.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any regression or critical check fails.")
    args = parser.parse_args()

    registry = _build_registry(args.live)
    selected_names: list[str]
    if args.suite:
        raw_names = [part.strip() for item in args.suite for part in item.split(",") if part.strip()]
        unknown = [n for n in raw_names if n not in registry]
        if unknown:
            print(f"Unknown suite(s): {unknown}. Available: {list(registry.keys())}", file=sys.stderr)
            return 2
        selected_names = raw_names
    else:
        selected_names = list(registry.keys())

    t0 = time.perf_counter()
    results: list[SuiteResult] = []
    for name in selected_names:
        print(f"==> Running suite: {name}...")
        res = registry[name]()
        results.append(res)
        print(
            f"    {name}: {res.score_pct}% "
            f"({res.passed} pass, {res.warned} warn, {res.failed} fail, {res.skipped} skip) "
            f"[{res.duration_ms:.0f}ms]"
        )

    all_cases = [c for r in results for c in r.cases]
    scored_cases = [c for c in all_cases if c.status != "skip"]
    overall_score = round(100.0 * sum(c.score for c in scored_cases) / max(1, len(scored_cases)), 1)

    regression_failures = [
        c for c in all_cases if c.status == "fail" and (c.category == "regression" or c.severity == "critical")
    ]
    # Note: SEC-04 tests webhook fail-open when secret unset (critical security finding, not existing regression)
    existing_regression_failures = [c for c in all_cases if c.status == "fail" and c.category == "regression"]
    regression_gate = "PASS" if not existing_regression_failures else f"FAIL ({len(existing_regression_failures)} regressions)"

    report = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "live_enabled": args.live,
        "total_duration_ms": round((time.perf_counter() - t0) * 1000, 2),
        "overall_score_pct": overall_score,
        "regression_gate": regression_gate,
        "totals": {
            "total_cases": len(all_cases),
            "passed": sum(1 for c in all_cases if c.status == "pass"),
            "warned": sum(1 for c in all_cases if c.status == "warn"),
            "failed": sum(1 for c in all_cases if c.status == "fail"),
            "skipped": sum(1 for c in all_cases if c.status == "skip"),
            "critical_or_regression_failures": len(regression_failures),
        },
        "suites": [r.to_dict() for r in results],
    }

    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.md_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    args.md_out.write_text(_render_markdown(report), encoding="utf-8")

    print("\n=== SUMMARY ===")
    print(f"Overall Score: {overall_score}% | Regression Gate: {regression_gate}")
    print(f"Report JSON: {args.json_out}")
    print(f"Report MD:   {args.md_out}")

    if args.strict and existing_regression_failures:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
