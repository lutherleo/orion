"""Render verdicts as SARIF 2.1.0 -- the format GitHub code scanning (and most security dashboards)
ingest. Pure: verdicts in, a JSON-ready dict out.

Only findings worth a human's attention are emitted: CONFIRM as `error`, INCONCLUSIVE as `warning`.
REJECT (checked out clean) and ERROR (the verifier itself failed) are not findings. Each result uses
the verifier-corrected location (`Verdict.location()`), one rule per CWE, and a stable
`partialFingerprints` entry so a code-scanning backend tracks the same bug across runs instead of
reopening it. A verdict with no file cannot be placed in the code, so it is left out and counted in
`runs[0].properties.unlocated` (the text report still lists it).

With a run `status` (`orion/runstatus.py`), the run also says whether it FINISHED: an `invocations`
entry with `executionSuccessful` (true only for COMPLETE), one `toolExecutionNotifications` error per
failed discovery shape or unverified lead, and `properties.runStatus`. So an empty `results` list from
a run whose agents crashed no longer reads like a clean scan. Without `status` the output is unchanged.
"""
from __future__ import annotations

import hashlib
from urllib.parse import quote

from .contracts import Verdict

SCHEMA_URI = "https://json.schemastore.org/sarif-2.1.0.json"
_LEVEL = {"CONFIRM": "error", "INCONCLUSIVE": "warning"}
_SECURITY_SEVERITY = {"LOW": "3.0", "MEDIUM": "5.5", "HIGH": "8.0", "CRITICAL": "9.5"}
_GENERIC_RULE = "orion/unclassified"


def _rule_id(cwe: str | None) -> str:
    return cwe or _GENERIC_RULE


def _rule(rule_id: str) -> dict:
    rule: dict = {"id": rule_id, "name": rule_id.replace("-", "").replace("/", "_"),
                  "shortDescription": {"text": rule_id},
                  "properties": {"tags": ["security"]}}
    if rule_id.startswith("CWE-"):
        n = rule_id.split("-", 1)[1]
        rule["helpUri"] = f"https://cwe.mitre.org/data/definitions/{n}.html"
        rule["properties"]["tags"].append(f"external/cwe/cwe-{n}")
    return rule


def _uri(path) -> str:
    """A repo-relative path as a SARIF uri reference: percent-encoded (a raw '#' made src/C#/Login.cs
    point at "src/C"; spaces, brackets and '%' are not valid in a uri) and relative to %SRCROOT% (a
    leading '/' resolved to the file-system root). Fingerprints keep the raw path."""
    return quote(str(path).lstrip("/"), safe="/")


def fingerprint(v: Verdict) -> str:
    """Stable identity of a finding across runs: its file, class and function/line -- not its
    wording, which changes every run."""
    loc = v.location()
    key = "|".join(str(x or "") for x in (loc["file"], loc["cwe"], loc["function"] or loc["line_start"]))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def _code_flow(path: list[dict] | None) -> dict | None:
    """A SARIF codeFlow from a lead's source->sink slice (`Lead.path`, set by the Orion-LM engine):
    one threadFlow location per path node that names a file, in order, with its role as the message.
    None when the lead carries no path (the Claude shapes), so their results are unchanged."""
    steps = []
    for node in path or []:
        if not isinstance(node, dict) or not node.get("file"):
            continue
        physical: dict = {"artifactLocation": {"uri": _uri(node["file"]), "uriBaseId": "%SRCROOT%"}}
        line = node.get("line")
        if isinstance(line, int) and not isinstance(line, bool) and line >= 1:
            physical["region"] = {"startLine": line}
        text = str(node.get("role") or "step") + (f": {node['code']}" if node.get("code") else "")
        steps.append({"location": {"physicalLocation": physical, "message": {"text": text[:300]}}})
    return {"threadFlows": [{"locations": steps}]} if steps else None


def _invocation(status: dict) -> dict:
    notes = []
    for p in status.get("problems") or []:
        where = (f"discovery shape {p.get('shape')}" if p.get("stage") == "discover"
                 else f"lead {p.get('lead')}" if p.get("stage") == "verify" else str(p.get("stage")))
        notes.append({"level": "error",
                      "descriptor": {"id": f"orion/{p.get('stage')}-failed"},
                      "message": {"text": f"{where} failed: {p.get('detail')}"[:1000]}})
    inv: dict = {"executionSuccessful": bool(status.get("complete")),
                 "properties": {"runStatus": status.get("state"), "summary": status.get("summary")}}
    if notes:
        inv["toolExecutionNotifications"] = notes
    return inv


def to_sarif(verdicts: list[Verdict], *, status: dict | None = None) -> dict:
    rules: dict[str, dict] = {}
    results: list[dict] = []
    unlocated = 0
    for v in verdicts:
        level = _LEVEL.get(v.decision)
        if level is None:
            continue
        loc = v.location()
        if not loc["file"]:
            unlocated += 1
            continue
        rule_id = _rule_id(loc["cwe"])
        rules.setdefault(rule_id, _rule(rule_id))
        region: dict = {}
        if loc["line_start"]:
            region["startLine"] = loc["line_start"]
            if loc["line_end"]:
                region["endLine"] = loc["line_end"]
        physical: dict = {"artifactLocation": {"uri": _uri(loc["file"]), "uriBaseId": "%SRCROOT%"}}
        if region:
            physical["region"] = region
        props = {"shape": v.lead.shape, "confidence": v.lead.confidence, "decision": v.decision,
                 "sinkCentrality": round(v.sink_centrality, 4), "verifyRoute": v.route}
        if v.severity:
            props["severity"] = v.severity
            props["security-severity"] = _SECURITY_SEVERITY[v.severity]
            # GitHub code scanning reads the severity from the RULE (reportingDescriptor) properties, not
            # the result's: the rule gets the highest severity among its results.
            rule_props = rules[rule_id]["properties"]
            if float(props["security-severity"]) > float(rule_props.get("security-severity", "0")):
                rule_props["security-severity"] = props["security-severity"]
        result = {
            "ruleId": rule_id,
            "level": level,
            "message": {"text": f"{v.lead.text}\n\nVerifier ({v.decision}): {v.reason}".strip()},
            "locations": [{"physicalLocation": physical}],
            "partialFingerprints": {"orion/v1": fingerprint(v)},
            "properties": props,
        }
        if loc["function"]:
            result["locations"][0]["logicalLocations"] = [{"name": loc["function"], "kind": "function"}]
        flow = _code_flow(v.lead.path)
        if flow is not None:
            result["codeFlows"] = [flow]
        results.append(result)
    run: dict = {
        "tool": {"driver": {
            "name": "Orion",
            "informationUri": "https://github.com/lutherleo/orion",
            "rules": [rules[k] for k in sorted(rules)],
        }},
        "originalUriBaseIds": {"%SRCROOT%": {"description": {"text": "the scanned repository"}}},
        "results": results,
        "properties": {"unlocated": unlocated},
    }
    if status is not None:
        run["invocations"] = [_invocation(status)]
        run["properties"]["runStatus"] = status.get("state")
    return {"$schema": SCHEMA_URI, "version": "2.1.0", "runs": [run]}
