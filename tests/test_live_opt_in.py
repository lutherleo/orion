"""The ORION_LIVE_NEO4J=1 opt-in turns 'Neo4j not reachable' from a skip into a failure, so CI's Neo4j job
(and any live run) cannot go green by skipping every graph-backed test against a dead database."""
import pytest

from tests.conftest import neo4j_down


def test_unreachable_neo4j_skips_without_the_opt_in(monkeypatch):
    monkeypatch.delenv("ORION_LIVE_NEO4J", raising=False)
    with pytest.raises(pytest.skip.Exception, match="Neo4j not reachable: down"):
        neo4j_down("down")


def test_unreachable_neo4j_fails_under_the_opt_in(monkeypatch):
    monkeypatch.setenv("ORION_LIVE_NEO4J", "1")
    with pytest.raises(pytest.fail.Exception, match="ORION_LIVE_NEO4J=1"):
        neo4j_down("down")
