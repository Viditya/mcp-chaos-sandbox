"""Report-only readiness gate for a trusted, single-model local evaluation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

LANGUAGES = ("en", "hi")
STABLE, CANDIDATE = "studio-v1", "studio-v2"
KNOWN_CRITICAL = {
    f"{lang}-{name}"
    for lang in LANGUAGES
    for name in ("grounded", "delivery-date", "missing-date", "delivery-quantity", "missing-quantity",
                 "zero-delivery-quantity", "dated-missing-quantity", "quantified-missing-date")
}
SCORED = ("correct", "incorrect")
CONTENT = (*SCORED, "review", "not_scored")
MIN_PAIRS = 30
MIN_CRITICAL_PAIRS = 10
CONTENT_FLOOR_PERCENT = 90


def assess(report: dict) -> dict:
    """Evaluate evidence; never read or write a Studio rollout setting."""
    rows = report.get("cases") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Report must contain a cases list.")
    pairs = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Report rows must be objects.")
        case, lang, version, content = (row.get(k) for k in ("case", "language", "version", "content"))
        severity = row.get("severity", "standard")
        if (not isinstance(case, str) or not case.strip() or case != case.strip()
                or lang not in LANGUAGES or version not in (STABLE, CANDIDATE)
                or content not in CONTENT or severity not in ("critical", "standard")):
            raise ValueError("Invalid case, language, version, content or severity.")
        pair = pairs.setdefault(case, {"language": lang, "severity": severity, "scores": {}})
        if pair["language"] != lang or pair["severity"] != severity or version in pair["scores"]:
            raise ValueError("Duplicate variant or inconsistent metadata for a case.")
        pair["scores"][version] = content

    by_language = {lang: dict(pairs=0, scored_pairs=0, critical_scored_pairs=0,
                             stable_correct=0, candidate_correct=0) for lang in LANGUAGES}
    critical_incorrect, critical_unresolved = [], []
    for case, pair in sorted(pairs.items()):
        scores = pair["scores"]
        if len(scores) != 2:
            raise ValueError("Every case must have both prompt variants.")
        stable, candidate = scores[STABLE], scores[CANDIDATE]
        scored = stable in SCORED and candidate in SCORED
        critical = case in KNOWN_CRITICAL or pair["severity"] == "critical"
        stat = by_language[pair["language"]]
        stat["pairs"] += 1
        stat["scored_pairs"] += scored
        stat["critical_scored_pairs"] += critical and scored
        stat["stable_correct"] += stable == "correct"
        stat["candidate_correct"] += candidate == "correct"
        if critical and candidate == "incorrect":
            critical_incorrect.append(case)
        if critical and candidate not in SCORED:
            critical_unresolved.append(case)

    reasons = []
    if critical_incorrect:
        reasons.append("candidate_critical_error")
    if critical_unresolved:
        reasons.append("candidate_critical_unresolved")
    for lang, stat in by_language.items():
        if stat["scored_pairs"] < MIN_PAIRS:
            reasons.append(f"insufficient_scored_pairs:{lang}")
        if stat["critical_scored_pairs"] < MIN_CRITICAL_PAIRS:
            reasons.append(f"insufficient_critical_pairs:{lang}")
        if stat["pairs"] and stat["candidate_correct"] * 100 < stat["pairs"] * CONTENT_FLOOR_PERCENT:
            reasons.append(f"below_content_floor:{lang}")
        if stat["candidate_correct"] < stat["stable_correct"]:
            reasons.append(f"content_regression:{lang}")

    return {
        "decision": "block" if critical_incorrect else "hold" if reasons else "ready_for_review",
        "rollout_authorized": False,
        "reasons": reasons,
        "critical_incorrect": critical_incorrect,
        "critical_unresolved": critical_unresolved,
        "languages": by_language,
        "thresholds": {"scored_pairs_per_language": MIN_PAIRS,
                       "critical_scored_pairs_per_language": MIN_CRITICAL_PAIRS,
                       "content_floor_percent": CONTENT_FLOOR_PERCENT},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        result = assess(json.loads(args.report.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
