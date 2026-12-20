"""Server-enforced read-only behaviour of GraphDB.run_cypher on the agents' (default) path against a
real Neo4j: the SERVER refuses a write even when the pre-check is bypassed, rows stream as JSON-safe
values past the limit, and the default timeout holds. The pure pre-check is covered by
tests/test_graphdb_guard.py; the lm (bounded) path by tests/test_graphdb_readonly_live.py.

Writes a throwaway scan to the shared Neo4j, so it runs only with ORION_LIVE_NEO4J=1 (the
`live_neo4j_writes` guard in conftest.py) and skips otherwise.
"""
from __future__ import annotations

import json

import pytest

from orion import graphdb
from orion.graphdb import GraphDB
from tests.conftest import neo4j_down

SID = "test-readonly-live"


@pytest.fixture
def db(live_neo4j_writes):
    try:
        d = GraphDB()
        if not d.ping():
            neo4j_down("ping returned false")
    except Exception as exc:  # noqa: BLE001
        neo4j_down(str(exc))
    with d._driver.session() as s:
        s.run("UNWIND range(1, 120) AS i CREATE (:CpgFile {scan_id:$sid, uid:toString(i), "
              "file_path:'f' + i})", sid=SID)
    yield d
    with d._driver.session() as s:
        s.run("MATCH (n {scan_id:$sid}) DETACH DELETE n", sid=SID)
    d.close()


def test_server_rejects_a_write_even_if_the_precheck_is_bypassed(db, monkeypatch):
    monkeypatch.setattr(graphdb, "blocked_reason", lambda q: None)
    res = db.run_cypher(SID, "CREATE (n:Nope {scan_id:$scan_id}) RETURN n")
    assert "error" in res
    with db._driver.session() as s:
        assert s.run("MATCH (n:Nope) RETURN count(n) AS c").single()["c"] == 0


def test_row_count_counts_past_the_limit_and_rows_are_json(db):
    res = db.run_cypher(SID, "MATCH (f:CpgFile {scan_id:$scan_id}) RETURN f", limit=10)
    assert res["row_count"] == 120 and len(res["rows"]) == 10
    json.dumps(res)                                   # nodes rendered as plain dicts
    assert res["rows"][0]["f"]["scan_id"] == SID


def test_runaway_query_times_out(db, monkeypatch):
    monkeypatch.setattr(graphdb.config, "CYPHER_TIMEOUT", 0.5)
    res = db.run_cypher(SID, "MATCH (a:CpgFile {scan_id:$scan_id}), (b:CpgFile {scan_id:$scan_id}), "
                             "(c:CpgFile {scan_id:$scan_id}), (d:CpgFile {scan_id:$scan_id}), "
                             "(e:CpgFile {scan_id:$scan_id}) "
                             "RETURN count(*) AS n")
    assert "error" in res
