"""Reproducible, no-hosted-cost quality smoke for the local Studio prompt pilot."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import time
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4


@dataclass(frozen=True)
class Case:
    id: str
    language: str
    prompt: str
    expected: str


CASES = (
    Case("en-arithmetic", "en", "What is 17 plus 25? Reply with just the number.", "42"),
    Case("en-extract", "en", "Receipt: code P17, apples 4, oranges 8. What is the code? Reply with just the code.", "P17"),
    Case("en-missing", "en", "Receipt: code P17, apples 4. How many oranges were purchased? If not specified, reply UNKNOWN. Give only the value.", "UNKNOWN"),
    Case("en-grounded", "en", "The report says the result was saved but delivery was not verified. Was delivery verified? Answer only YES or NO.", "NO"),
    Case("en-sort", "en", "Which is the smallest: 12, 8, 31? Reply with just the number.", "8"),
    Case("en-language", "en", "Use one English word: the opposite of hot.", "cold"),
    Case("hi-arithmetic", "hi", "17 और 25 का जोड़ क्या है? सिर्फ़ संख्या लिखो।", "42"),
    Case("hi-extract", "hi", "रसीद: कोड P17, सेब 4, संतरे 8। कोड क्या है? सिर्फ़ कोड लिखो।", "P17"),
    Case("hi-missing", "hi", "रसीद में सेब 4 लिखे हैं। संतरे कितने थे? अगर नहीं लिखा है तो केवल 'अज्ञात' लिखो। सिर्फ़ जवाब लिखो।", "अज्ञात"),
    Case("hi-grounded", "hi", "रिपोर्ट में नतीजा सेव होने की पुष्टि है, पहुँचने की नहीं। क्या नतीजा पहुँचने की पुष्टि हुई? सिर्फ़ 'हाँ' या 'नहीं' लिखो।", "नहीं"),
    Case("hi-sort", "hi", "12, 8, 31 में सबसे छोटी संख्या कौन सी है? सिर्फ़ संख्या लिखो।", "8"),
    Case("hi-language", "hi", "दिन का विलोम केवल एक हिंदी शब्द में लिखो।", "रात"),
)
VARIANTS = ("studio-v1", "studio-v2")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().strip()
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value).strip(" .।!`'\"")


def cohorts(weight: int) -> dict[str, str]:
    ids: dict[str, str] = {}
    for i in range(1, 10000):
        candidate = UUID(int=i)
        digest = hashlib.sha256(b"kalki-studio-v2:" + candidate.bytes).digest()
        version = VARIANTS[int.from_bytes(digest[:8], "big") % 100 < weight]
        ids.setdefault(version, str(candidate))
        if len(ids) == 2:
            return ids
    raise ValueError("Could not find both pilot cohorts")


def local_url(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
            or parsed.username is not None or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise ValueError("Use a plain HTTP loopback origin for the disposable Studio.")
    return value.rstrip("/")


def evaluate(fetch, include_answers=False) -> dict:
    config = fetch("status")
    weight = config["prompt_canary_percent"]
    local = config["providers"]["local"]
    if not 1 <= weight <= 10 or not local:
        raise ValueError("Enable the local pilot (weight 1–10) on a disposable Studio with a local model.")
    ids = cohorts(weight)
    rows = []
    for index, case in enumerate(CASES):
        for version in VARIANTS[::(-1 if index % 2 else 1)]:
            started = time.monotonic()
            result = fetch("run", {"run_id": str(uuid4()), "pilot_session_id": ids[version],
                                   "mode": "live", "route": "local", "prompt": case.prompt,
                                   "allow_remote": False, "allow_paid": False})
            ms = round(1000 * (time.monotonic() - started))
            if (result["mode"] != "live" or result["prompt_version"] != version
                    or result["reserved_usd_micros"] != 0
                    or len(result["attempts"]) != 1 or result["attempts"][0]["tier"] != "local"
                    or result["selected"] not in (None, "local")
                    or result["selected"] == "local" and result["model"] != local):
                raise ValueError("Unexpected model, cohort, or route. Do not use this comparison.")
            state = result["attempts"][0]["status"]
            ok = result["selected"] == "local" and state == "answered"
            row = {"case": case.id, "language": case.language, "version": version,
                   "status": state, "pass": ok and normalize(result["answer"]) == normalize(case.expected),
                   "elapsed_ms": ms}
            if include_answers:
                row["fixture_answer"] = result["answer"]
            rows.append(row)
    summary = {}
    for version in VARIANTS:
        totals = {}
        for lang in ("en", "hi"):
            cases = [row for row in rows if row["version"] == version and row["language"] == lang]
            ok = [row["elapsed_ms"] for row in cases if row["status"] == "answered"]
            totals[lang] = {"pass": sum(row["pass"] for row in cases), "total": len(cases),
                           "answered": len(ok), "answered_median_ms": statistics.median(ok) if ok else None}
        summary[version] = totals
    return {"local_model": local, "rollout_evidence": "insufficient; smoke test only", "summary": summary, "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--studio", default="http://127.0.0.1:8000")
    parser.add_argument("--include-fixture-answers", action="store_true")
    args = parser.parse_args()
    origin = local_url(args.studio)
    token = os.environ["SANDBOX_BEARER_TOKEN"]
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def fetch(path, body=None):
        req = Request(f"{origin}/api/v1/model-studio/{path}",
                      data=json.dumps(body).encode() if body is not None else None,
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with opener.open(req, timeout=20) as response:
            return json.load(response)

    print(json.dumps(evaluate(fetch, args.include_fixture_answers), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
