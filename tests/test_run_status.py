"""A scan says how it ENDED, apart from what it found: COMPLETE / PARTIAL / FAILED / CANCELLED in
run.json, the SARIF and report.txt, and an incomplete run exits 3 instead of looking like a clean scan.
Also: the verdict log survives a torn last record, and a resume refuses a checkout that moved.

Token-free: the real CLI, the real discovery fan-out and the real verify_all run; only `claude -p`
(`claude_cli.run_agent`), the graph and the semantic index are stubbed."""
from __future__ import annotations

import dataclasses
import json
import subprocess

import pytest

from orion import claude_cli, cli, discover, embed, graph_build, graphdb, runstatus
from orion.contracts import Lead, Verdict
from orion.graph import scans


class _NoGraph:
    def node_count(self, scan_id):
        return 10

    def close(self):
        pass


@pytest.fixture
def run_dir(tmp_path, monkeypatch):
    d = tmp_path / "run"
    d.mkdir()
    monkeypatch.setattr(cli, "_run_dir", lambda scan_id: str(d))
    monkeypatch.setattr(embed, "ensure_exploit_index", lambda: False)
    monkeypatch.setattr(embed, "index", lambda *a, **k: None)
    monkeypatch.setattr(graphdb, "GraphDB", _NoGraph)
    monkeypatch.setattr(scans, "check_usable", lambda *a, **k: None)
    return d


def _agent(*, failing_shapes=(), verdict="CONFIRM"):
    """One fake `claude -p` for both stages: a discovery sweep answers one located lead per shape (or
    fails for `failing_shapes`); a verifier call answers `verdict` ("ERROR" = the call failed)."""
    def run_agent(session_id, system, message, **kw):
        if "Begin your Shape" in message:
            shape = message.split("Begin your Shape ")[1].split()[0]
            if shape in failing_shapes:
                return {"_error": f"claude -p exited 1 (shape {shape})"}
            return {"leads": [{"text": f"lead-{shape} sql injection", "evidence": "q", "confidence": "HIGH",
                               "file": f"app/{shape}.js", "line_start": 3, "cwe": "CWE-89"}]}
        if verdict == "ERROR":
            return {"_error": "verifier crashed"}
        return {"decision": verdict, "reason": "checked"}
    return run_agent


def _scan(run_dir, *extra):
    rc = cli.main(["scan", "--scan-id", "sid", "--quiet", *extra])
    status = json.loads((run_dir / "run.json").read_text())
    sarif = json.loads((run_dir / "results.sarif").read_text())
    return rc, status, sarif


def test_a_complete_run_says_so_and_exits_0(run_dir, monkeypatch):
    monkeypatch.setattr(claude_cli, "run_agent", _agent(verdict="REJECT"))
    rc, status, sarif = _scan(run_dir)
    assert rc == 0 and status["state"] == "COMPLETE" and status["exit_code"] == 0
    inv = sarif["runs"][0]["invocations"][0]
    assert inv["executionSuccessful"] is True and "toolExecutionNotifications" not in inv
    assert sarif["runs"][0]["properties"]["runStatus"] == "COMPLETE"
    assert (run_dir / "report.txt").read_text().startswith("Run status: COMPLETE")


def test_one_failed_discovery_shape_is_partial_not_a_clean_scan(run_dir, monkeypatch):
    """The review's first case: one of four discovery agents fails. Used to be exit 0."""
    monkeypatch.setattr(claude_cli, "run_agent", _agent(failing_shapes={"B"}, verdict="REJECT"))
    rc, status, sarif = _scan(run_dir)
    assert rc == 3
    assert status["state"] == "PARTIAL" and status["discovery_failures"] == 1 and status["shapes"] == 4
    assert [p["shape"] for p in status["problems"]] == ["B"]
    inv = sarif["runs"][0]["invocations"][0]
    assert inv["executionSuccessful"] is False
    assert "discovery shape B failed" in inv["toolExecutionNotifications"][0]["message"]["text"]
    assert sarif["runs"][0]["results"] == []           # REJECTs only: the empty list is now explained
    assert (run_dir / "report.txt").read_text().startswith("Run status: PARTIAL")
    meta = json.loads((run_dir / "leads.json").read_text())
    assert meta["discovery"] == {"shapes": 4, "failures": [{"shape": "B", "reason": "claude -p exited 1 (shape B)"}]}


@pytest.mark.parametrize("flags, code", [
    ((), 3),                                            # default: an incomplete run fails CI
    (("--allow-partial",), 0),                          # opt-in: accept a PARTIAL run
    (("--allow-partial", "--fail-on", "inconclusive"), 3),   # an unchecked lead is worse than INCONCLUSIVE
    (("--fail-on", "confirm"), 3),                      # no CONFIRM: the incomplete run still fails
])
def test_partial_exit_codes(run_dir, monkeypatch, flags, code):
    monkeypatch.setattr(claude_cli, "run_agent", _agent(failing_shapes={"C"}, verdict="REJECT"))
    rc, status, _ = _scan(run_dir, *flags)
    assert (rc, status["state"]) == (code, "PARTIAL")


def test_a_fail_on_hit_still_exits_1_on_a_partial_run(run_dir, monkeypatch):
    monkeypatch.setattr(claude_cli, "run_agent", _agent(failing_shapes={"C"}, verdict="CONFIRM"))
    rc, status, sarif = _scan(run_dir, "--fail-on", "confirm")
    assert rc == 1 and status["state"] == "PARTIAL"     # findings first; the state still says PARTIAL
    assert len(sarif["runs"][0]["results"]) == 3


def test_verification_that_only_errors_is_failed(run_dir, monkeypatch):
    """The review's second case: every verifier call fails. Used to be exit 0 with an empty SARIF."""
    monkeypatch.setattr(claude_cli, "run_agent", _agent(verdict="ERROR"))
    rc, status, sarif = _scan(run_dir, "--allow-partial")
    assert rc == 3 and status["state"] == "FAILED" and status["errors"] == 4 and status["verified"] == 0
    inv = sarif["runs"][0]["invocations"][0]
    assert inv["executionSuccessful"] is False and len(inv["toolExecutionNotifications"]) == 4


def test_every_shape_failing_is_failed_and_still_reported(run_dir, monkeypatch):
    monkeypatch.setattr(claude_cli, "run_agent", _agent(failing_shapes={"A", "B", "C", "D"}))
    rc, status, _ = _scan(run_dir, "--allow-partial")
    assert rc == 3 and status["state"] == "FAILED" and status["summary"] == "every discovery shape failed"


def test_a_resumed_run_stays_partial_when_its_discovery_was(run_dir, monkeypatch):
    monkeypatch.setattr(claude_cli, "run_agent", _agent(failing_shapes={"D"}, verdict="ERROR"))
    _scan(run_dir)
    monkeypatch.setattr(claude_cli, "run_agent", _agent(verdict="REJECT"))
    rc = cli.main(["scan", "--resume", str(run_dir), "--quiet"])
    status = json.loads((run_dir / "run.json").read_text())
    assert rc == 3 and status["state"] == "PARTIAL" and status["errors"] == 0
    assert [p["shape"] for p in status["problems"]] == ["D"]


def test_a_pipeline_crash_is_recorded_as_failed(run_dir, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("graph went away")
    monkeypatch.setattr(discover, "discover", boom)
    with pytest.raises(RuntimeError):
        cli.main(["scan", "--scan-id", "sid", "--quiet"])
    status = json.loads((run_dir / "run.json").read_text())
    assert status["state"] == "FAILED" and "graph went away" in status["summary"]


def test_exit_code_rules():
    for state, allow, fail_on, want in [("COMPLETE", False, "none", 0), ("PARTIAL", False, "none", 3),
                                        ("PARTIAL", True, "none", 0), ("PARTIAL", True, "inconclusive", 3),
                                        ("FAILED", True, "none", 3), ("CANCELLED", True, "none", 3)]:
        assert runstatus.exit_code({"state": state}, 0, fail_on, allow_partial=allow) == want
    assert runstatus.exit_code({"state": "FAILED"}, 1, "confirm") == 1


def test_sarif_without_a_status_is_unchanged():
    from orion import sarif
    assert "invocations" not in sarif.to_sarif([])["runs"][0]
    assert sarif.to_sarif([])["runs"][0]["properties"] == {"unlocated": 0}


# ── the verdict log: a torn last record never takes the next verdict down with it ─────────────────

LEADS = [Lead(index=i, shape="A", text=f"lead-{i}", evidence="e", confidence="HIGH") for i in range(3)]


def _leads_file(d):
    (d / "leads.json").write_text(json.dumps(
        {"scan_id": "sid", "repo": None, "leads": [dataclasses.asdict(lead) for lead in LEADS]}))


def test_append_after_a_torn_record_keeps_the_new_verdict(tmp_path):
    _leads_file(tmp_path)
    cli._append_verdict(str(tmp_path), Verdict(LEADS[0], "CONFIRM", "r0"))
    with open(tmp_path / "verdicts.jsonl", "a") as f:
        f.write('{"lead": {"index": 1, "shape": "A"')         # crash mid-write: no newline
    cli._append_verdict(str(tmp_path), Verdict(LEADS[2], "REJECT", "r2"))
    _, _, _, finished = cli._load_run(str(tmp_path))
    assert {i: v.decision for i, v in finished.items()} == {0: "CONFIRM", 2: "REJECT"}
    assert all(json.loads(line) for line in (tmp_path / "verdicts.jsonl").read_text().splitlines())


def test_a_complete_record_that_only_lost_its_newline_is_kept(tmp_path):
    _leads_file(tmp_path)
    whole = json.dumps(dataclasses.asdict(Verdict(LEADS[1], "INCONCLUSIVE", "r1")), default=str)
    (tmp_path / "verdicts.jsonl").write_text(whole)          # the write finished, the "\n" did not
    cli._append_verdict(str(tmp_path), Verdict(LEADS[0], "CONFIRM", "r0"))
    _, _, _, finished = cli._load_run(str(tmp_path))
    assert {i: v.decision for i, v in finished.items()} == {0: "CONFIRM", 1: "INCONCLUSIVE"}


def test_repeated_interruptions_lose_only_the_torn_records(tmp_path):
    _leads_file(tmp_path)
    log = tmp_path / "verdicts.jsonl"
    for i, lead in enumerate(LEADS):
        with open(log, "a") as f:
            f.write('{"lead": {"ind')                         # a crash before every append
        cli._append_verdict(str(tmp_path), Verdict(lead, "REJECT", f"r{i}"))
        _, _, _, finished = cli._load_run(str(tmp_path))      # reopened after each recovery
        assert sorted(finished) == list(range(i + 1))
    assert len(log.read_text().splitlines()) == 3


# ── scan identity and resume: the source on disk must be the one the leads describe ───────────────

def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    (r / "app.py").write_text("print('hi')\n")
    _git(r, "init", "-q")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "init")
    return r


def test_uncommitted_changes_change_the_scan_id(repo):
    clean = graph_build.scan_id_for(str(repo))
    head = graph_build._commit_sha(str(repo))
    import hashlib
    assert clean == hashlib.sha1(f"{repo}|{head}".encode()).hexdigest()   # a clean tree: the old formula
    (repo / "cpg.bin").write_bytes(b"joern")                  # Orion's own artifact: not a change
    assert graph_build.scan_id_for(str(repo)) == clean
    (repo / "app.py").write_text("print('changed')\n")
    edited = graph_build.scan_id_for(str(repo))
    assert edited != clean and graph_build.scan_id_for(str(repo)) == edited     # deterministic
    (repo / "app.py").write_text("print('changed again')\n")
    assert graph_build.scan_id_for(str(repo)) not in (clean, edited)
    (repo / "app.py").write_text("print('hi')\n")
    (repo / "new.py").write_text("x = 1\n")                   # an untracked source file counts
    assert graph_build.scan_id_for(str(repo)) not in (clean, edited)
    (repo / "new.py").unlink()
    assert graph_build.scan_id_for(str(repo)) == clean


def test_a_plain_directory_keeps_its_identity(tmp_path):
    assert graph_build.source_state(str(tmp_path)) == {"commit": "nocommit", "dirty": None}


def _scan_repo(repo, run_dir, monkeypatch):
    monkeypatch.setattr(claude_cli, "run_agent", _agent(verdict="ERROR"))
    cli.main(["scan", str(repo), "--scan-id", "sid", "--quiet"])
    assert json.loads((run_dir / "leads.json").read_text())["source"] == graph_build.source_state(str(repo))
    monkeypatch.setattr(claude_cli, "run_agent", _agent(verdict="REJECT"))


def test_resume_refuses_a_checkout_on_another_commit(repo, run_dir, monkeypatch, capsys):
    _scan_repo(repo, run_dir, monkeypatch)
    (repo / "app.py").write_text("print('fixed')\n")
    _git(repo, "commit", "-qam", "fix")
    assert cli.main(["scan", "--resume", str(run_dir), "--quiet"]) == 2
    assert "cannot resume" in capsys.readouterr().err


def test_resume_refuses_new_uncommitted_changes(repo, run_dir, monkeypatch, capsys):
    _scan_repo(repo, run_dir, monkeypatch)
    (repo / "app.py").write_text("print('local edit')\n")
    assert cli.main(["scan", "--resume", str(run_dir), "--quiet"]) == 2
    assert "uncommitted changes" in capsys.readouterr().err


def test_resume_proceeds_on_the_same_source(repo, run_dir, monkeypatch):
    _scan_repo(repo, run_dir, monkeypatch)
    assert cli.main(["scan", "--resume", str(run_dir), "--quiet"]) == 0
    assert json.loads((run_dir / "run.json").read_text())["state"] == "COMPLETE"
