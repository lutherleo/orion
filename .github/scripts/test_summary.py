"""Turn pytest JUnit XML reports into a GitHub step summary: passed / failed / skipped per suite, plus
the skip reasons grouped and counted, so a green run shows what it did NOT run.

    python .github/scripts/test_summary.py "<job title>" reports/*.xml >> "$GITHUB_STEP_SUMMARY"

A missing or unreadable report is listed as such (its suite crashed before writing one); never as zero
tests. Stdlib only.
"""
from __future__ import annotations

import collections
import os
import sys
import xml.etree.ElementTree as ET


def _suite(path: str) -> dict:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    tot = collections.Counter()
    reasons: collections.Counter = collections.Counter()
    for s in suites:
        for case in s.iter("testcase"):
            if case.find("failure") is not None:
                tot["failed"] += 1
            elif case.find("error") is not None:
                tot["errors"] += 1
            elif (sk := case.find("skipped")) is not None:
                tot["skipped"] += 1
                msg = (sk.get("message") or "").strip().splitlines()
                reasons[(msg[0] if msg else "(no reason)")[:160]] += 1
            else:
                tot["passed"] += 1
    return {"tot": tot, "reasons": reasons}


def main(title: str, paths: list[str]) -> int:
    print(f"### {title}\n")
    print("| Suite | Passed | Failed | Errors | Skipped |")
    print("|---|---:|---:|---:|---:|")
    all_reasons: collections.Counter = collections.Counter()
    for p in paths:
        name = os.path.splitext(os.path.basename(p))[0]
        try:
            r = _suite(p)
        except (OSError, ET.ParseError) as exc:
            print(f"| {name} | no report ({type(exc).__name__}) | | | |")
            continue
        t = r["tot"]
        print(f"| {name} | {t['passed']} | {t['failed']} | {t['errors']} | {t['skipped']} |")
        all_reasons.update(r["reasons"])
    if all_reasons:
        print("\n<details><summary>Skip reasons</summary>\n")
        print("| Count | Reason |")
        print("|---:|---|")
        for reason, n in all_reasons.most_common():
            print(f"| {n} | {reason.replace('|', '/')} |")
        print("\n</details>")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2:]))
