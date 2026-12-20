"""How a scan ENDED, kept apart from what it FOUND.

A scan with no findings and a scan whose agents crashed used to look the same: exit 0, an empty SARIF.
Every run now ends in one of four states, recorded in `<run_dir>/run.json`, in the SARIF
(`runs[0].invocations[0].executionSuccessful` + `toolExecutionNotifications`, and
`runs[0].properties.runStatus`) and at the top of `report.txt`:

    COMPLETE   every discovery shape answered and every lead got a verdict
    PARTIAL    some of the work failed: a discovery shape errored, or some leads have only an ERROR
               verdict (the verifier failed on them), or Orion-LM batches were not judged
    FAILED     nothing usable came back: every discovery shape failed, every lead ended in ERROR, or
               the pipeline itself raised
    CANCELLED  stopped by Ctrl-C / the UI's Stop before it finished (`--resume` can finish it)

Exit codes (`exit_code`): a `--fail-on` hit is 1, as before; otherwise FAILED is 3 and PARTIAL is 3
unless `--allow-partial` was given. `--fail-on inconclusive` treats an unchecked lead as at least as
worrying as an INCONCLUSIVE one, so a PARTIAL run fails it even with `--allow-partial`.

Stdlib + contracts only, so the report writers and the UI can use it without the heavy imports.
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

COMPLETE, PARTIAL, FAILED, CANCELLED = "COMPLETE", "PARTIAL", "FAILED", "CANCELLED"
STATES = (COMPLETE, PARTIAL, FAILED, CANCELLED)
EXIT_INCOMPLETE = 3
RUN_FILE = "run.json"


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def assess(verdicts: list, *, discovery_failures: list[dict] | None = None,
           shapes_total: int = 0) -> dict:
    """The run's status dict from what it produced. `discovery_failures` are the shapes that failed
    (`{"shape", "reason"}`), out of `shapes_total` shapes run (0 when discovery was not the Claude
    fleet, e.g. the lm engine, whose unjudged batches arrive as ERROR verdicts instead)."""
    discovery_failures = list(discovery_failures or [])
    problems: list[dict] = [{"stage": "discover", "shape": f.get("shape"), "detail": str(f.get("reason"))}
                            for f in discovery_failures]
    errors = [v for v in verdicts if v.decision == "ERROR"]
    problems += [{"stage": "verify", "lead": v.lead.index, "detail": str(v.reason)} for v in errors]
    checked = len(verdicts) - len(errors)
    if shapes_total and len(discovery_failures) >= shapes_total:
        state, why = FAILED, "every discovery shape failed"
    elif verdicts and not checked:
        state, why = FAILED, "no lead could be verified (every verdict is ERROR)"
    elif problems:
        bits = []
        if discovery_failures:
            bits.append(f"{len(discovery_failures)} of {shapes_total or '?'} discovery shapes failed")
        if errors:
            bits.append(f"{len(errors)} of {len(verdicts)} leads not verified (ERROR)")
        state, why = PARTIAL, "; ".join(bits)
    else:
        state, why = COMPLETE, "every shape answered and every lead was verified"
    return {"state": state, "complete": state == COMPLETE, "summary": why, "problems": problems,
            "leads": len(verdicts), "verified": checked, "errors": len(errors),
            "discovery_failures": len(discovery_failures), "shapes": shapes_total}


def aborted(state: str, exc: BaseException | None = None) -> dict:
    """The status of a run that never reached its report: CANCELLED (interrupt) or FAILED (raised)."""
    detail = "stopped before it finished; `orion scan --resume <run_dir>` can finish it" \
        if state == CANCELLED else f"{exc.__class__.__name__}: {exc}" if exc else "the scan raised"
    return {"state": state, "complete": False, "summary": detail,
            "problems": [] if state == CANCELLED else [{"stage": "pipeline", "detail": detail}]}


def exit_code(status: dict, findings_hit: int, fail_on: str, *, allow_partial: bool = False) -> int:
    """1 for a --fail-on hit (findings first, as before); else 3 for an incomplete run; else 0."""
    if findings_hit:
        return findings_hit
    state = status.get("state")
    if state in (FAILED, CANCELLED):
        return EXIT_INCOMPLETE
    if state == PARTIAL and (not allow_partial or fail_on == "inconclusive"):
        return EXIT_INCOMPLETE
    return 0


def write(run_dir, status: dict, **extra) -> None:
    """Write `<run_dir>/run.json` (status + `extra`, e.g. exit_code), atomically: a reader never sees
    half a file, and a later write (a resume finishing the run) replaces an earlier one."""
    payload = {**status, **extra, "updated_at": _now()}
    path = Path(run_dir, RUN_FILE)
    tmp = path.with_name(f".{RUN_FILE}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def read(run_dir) -> dict | None:
    """`<run_dir>/run.json`, or None when absent or unreadable (runs from before run states existed)."""
    try:
        data = json.loads(Path(run_dir, RUN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("state") in STATES else None


def headline(status: dict) -> str:
    """One line for report.txt and the console."""
    return f"Run status: {status['state']} -- {status.get('summary', '')}".rstrip(" -")
