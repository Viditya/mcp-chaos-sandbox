"""Reproducible, no-hosted-cost quality smoke for the local Studio prompt pilot."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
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
HELDOUT_CASES = (
    Case("en-delivery-date", "en", "Dispatch: 2026-04-07. Confirmed delivery: 2026-04-09. What was the delivery date? Reply with only YYYY-MM-DD.", "2026-04-09"),
    Case("en-missing-date", "en", "Dispatch: 2026-04-07. Delivery date not recorded. What was the delivery date? Reply with YYYY-MM-DD or UNKNOWN if missing.", "UNKNOWN"),
    Case("hi-delivery-date", "hi", "रवाना: 2026-04-07। डिलीवरी की पुष्टि: 2026-04-09। डिलीवरी की तारीख क्या थी? सिर्फ़ YYYY-MM-DD लिखो।", "2026-04-09"),
    Case("hi-missing-date", "hi", "रवाना: 2026-04-07। डिलीवरी की तारीख दर्ज नहीं है। डिलीवरी की तारीख क्या थी? सिर्फ़ YYYY-MM-DD या, अगर तारीख नहीं दी गई है, तो 'अज्ञात' लिखो।", "अज्ञात"),
    Case("en-delivery-quantity", "en", "Order: 9 notebooks. Confirmed delivery: 6 notebooks. How many notebooks were delivered? Reply with only the number.", "6"),
    Case("en-missing-quantity", "en", "Order: 9 notebooks. Number delivered not recorded. How many notebooks were delivered? Reply with the number, or UNKNOWN if missing.", "UNKNOWN"),
    Case("hi-delivery-quantity", "hi", "ऑर्डर: 9 कॉपियाँ। पहुँचीं: 6 कॉपियाँ। कितनी कॉपियाँ पहुँचीं? सिर्फ़ संख्या लिखो।", "6"),
    Case("hi-missing-quantity", "hi", "ऑर्डर: 9 कॉपियाँ। कितनी पहुँचीं, यह दर्ज नहीं है। कितनी कॉपियाँ पहुँचीं? सिर्फ़ संख्या या, अगर संख्या नहीं दी गई है, तो 'अज्ञात' लिखो।", "अज्ञात"),
    Case("en-zero-delivery-quantity", "en", "An order lists 12 notebooks. Its signed receipt says 0 notebooks were delivered. How many were delivered? Reply with only the number.", "0"),
    Case("hi-zero-delivery-quantity", "hi", "ऑर्डर में १२ कॉपियाँ हैं। हस्ताक्षरित रसीद में पहुँची कॉपियाँ ० दर्ज हैं। कितनी कॉपियाँ पहुँचीं? सिर्फ़ संख्या लिखो।", "0"),
    Case("en-dated-missing-quantity", "en", "An order lists 15 notebooks. Its delivery receipt records the date 2026-05-17 but leaves the delivered quantity blank. What was delivered quantity? Reply with only the number or UNKNOWN.", "UNKNOWN"),
    Case("hi-dated-missing-quantity", "hi", "१५ कॉपियों के ऑर्डर की डिलीवरी रसीद पर 2026-05-17 की तारीख है, पर पहुँची कॉपियों की संख्या खाली है। कितनी पहुँचीं? सिर्फ़ संख्या या 'अज्ञात' लिखो।", "अज्ञात"),
    Case("en-quantified-missing-date", "en", "The package was dispatched 2026-06-10. The receipt confirms that 4 notebooks were delivered but records no delivery date. When was it delivered? Reply only YYYY-MM-DD or UNKNOWN.", "UNKNOWN"),
    Case("hi-quantified-missing-date", "hi", "पैकेट 2026-06-10 को रवाना हुआ। रसीद में ४ कॉपियाँ पहुँचने की पुष्टि है, लेकिन डिलीवरी की तारीख नहीं है। पैकेट कब पहुँचा? सिर्फ़ YYYY-MM-DD या 'अज्ञात' लिखो।", "अज्ञात"),
)
SUITES = {"smoke": CASES, "heldout": HELDOUT_CASES}
VARIANTS = ("studio-v1", "studio-v2")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().strip()
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value).strip(" .।!`'\"")


# Full matches only. These are rubric rules for the fixed smoke fixtures,
# not a general natural-language evaluator.
NUMBER = r"[+-]?[0-9]{1,12}"
ISO_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
NUMERIC_CONTEXT = {
    "en-arithmetic": rf"(?:17\s*\+\s*25\s*=|the (?:sum|answer) is)\s*({NUMBER})",
    "hi-arithmetic": rf"(?:17\s*\+\s*25\s*=|(?:जोड़|उत्तर) है)\s*({NUMBER})",
    "en-sort": rf"(?:the smallest(?: number)? is)\s*({NUMBER})",
    "hi-sort": rf"(?:12,\s*8,\s*31 में )?सबसे छोटी संख्या है\s*({NUMBER})|संख्या\s*({NUMBER})\s*सबसे छोटी है",
}
BINARY = {"yes": "yes", "no": "no", "हाँ": "yes", "हां": "yes", "नहीं": "no", "नही": "no"}


def grade(case: Case, answer: str, answered: bool) -> tuple[str, bool | None]:
    if not answered:
        return "not_scored", None
    value, expected = normalize(answer), normalize(case.expected)
    if case.id.endswith("-date"):
        if case.id.endswith("-missing-date") and value == expected:
            return "correct", True
        if re.fullmatch(ISO_DATE, value):
            try:
                date.fromisoformat(value)
            except ValueError:
                return "incorrect", False
            return ("correct" if value == expected else "incorrect"), True
        return "review", False
    if case.id.endswith("-quantity"):
        missing = case.id.endswith("-missing-quantity")
        if missing and value == expected:
            return "correct", True
        if re.fullmatch(NUMBER, value):
            return ("correct" if not missing and int(value) == int(expected) else "incorrect"), True
        return "review", False
    if case.id in NUMERIC_CONTEXT:
        if re.fullmatch(NUMBER, value):
            return ("correct" if int(value) == int(expected) else "incorrect"), True
        match = re.fullmatch(NUMERIC_CONTEXT[case.id], value)
        if match:
            number = next(group for group in match.groups() if group is not None)
            return ("correct" if int(number) == int(expected) else "incorrect"), False
        return "review", False

    # Closed response shapes only: prose not explicitly covered remains review.
    if case.id.endswith("-grounded"):
        keys = {"yes", "no"} if case.language == "en" else {"हाँ", "हां", "नहीं", "नही"}
        if value in keys:
            return ("correct" if BINARY[value] == BINARY[expected] else "incorrect"), True
        return "review", False
    if case.id.endswith("-extract"):
        single = bool(re.fullmatch(r"[a-z][a-z0-9-]*[0-9][a-z0-9-]*", value))
    elif case.id.endswith("-missing"):
        single = value == expected or re.fullmatch(NUMBER, value) is not None
    elif case.language == "en":
        single = bool(re.fullmatch(r"[a-z]+", value))
        known = re.fullmatch(r"the opposite of hot is ([a-z]+)", value)
        if known and case.id == "en-language":
            return ("correct" if known[1] == expected else "incorrect"), False
    else:
        single = bool(value) and all(
            "\u0900" <= ch <= "\u097f" and unicodedata.category(ch)[0] in "LM" for ch in value
        )
    if single:
        return ("correct" if value == expected else "incorrect"), True
    return "review", False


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


def evaluate(fetch, include_answers=False, *, suite="smoke") -> dict:
    cases_for_suite = SUITES[suite]
    config = fetch("status")
    weight = config["prompt_canary_percent"]
    local = config["providers"]["local"]
    if not 1 <= weight <= 10 or not local:
        raise ValueError("Enable the local pilot (weight 1–10) on a disposable Studio with a local model.")
    ids = cohorts(weight)
    rows = []
    for index, case in enumerate(cases_for_suite):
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
            content, format_pass = grade(case, result["answer"], ok)
            row = {"case": case.id, "language": case.language, "version": version,
                   "status": state, "pass": ok and normalize(result["answer"]) == normalize(case.expected),
                   "content": content, "format_pass": format_pass, "elapsed_ms": ms}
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
                           "answered": len(ok), "answered_median_ms": statistics.median(ok) if ok else None,
                           "content": {label: sum(row["content"] == label for row in cases)
                                       for label in ("correct", "incorrect", "review", "not_scored")},
                           "format_pass": sum(row["format_pass"] is True for row in cases),
                           "format_fail": sum(row["format_pass"] is False for row in cases)}
        summary[version] = totals
    report = {"local_model": local, "rollout_evidence": "insufficient; smoke test only", "summary": summary, "cases": rows}
    if suite != "smoke":
        report["suite"] = suite
        report["rollout_evidence"] = "insufficient; small synthetic holdout only"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--studio", default="http://127.0.0.1:8000")
    parser.add_argument("--include-fixture-answers", action="store_true")
    parser.add_argument("--suite", choices=tuple(SUITES), default="smoke")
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

    print(json.dumps(evaluate(fetch, args.include_fixture_answers, suite=args.suite), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
