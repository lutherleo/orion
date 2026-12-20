import os

import pytest


@pytest.fixture
def hermetic_git(monkeypatch):
    """Real git, but blind to the developer's global/system config (signing, diff prefixes, hooks) and
    with a fixed identity, so commit/diff tests are reproducible on any machine."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.com"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.com")):
        monkeypatch.setenv(k, v)
    # Tests clone over file://. Since git 2.38.1 a partial clone's lazy blob fetch (a later `git show`)
    # runs with protocol.file.allow=user and is refused ("transport 'file' not allowed"), so allow it here;
    # real fetches use https and are unaffected. core.longpaths: on Windows a snapshot under pytest's deep
    # temp dir passes MAX_PATH ("Filename too long"); ignored elsewhere.
    for k, v in (("GIT_CONFIG_COUNT", "2"), ("GIT_CONFIG_KEY_0", "protocol.file.allow"),
                 ("GIT_CONFIG_VALUE_0", "always"), ("GIT_CONFIG_KEY_1", "core.longpaths"),
                 ("GIT_CONFIG_VALUE_1", "true")):
        monkeypatch.setenv(k, v)


@pytest.fixture
def needs_tree_sitter() -> None:
    """Request this fixture in a test that parses source with Orion-LM's code index (tree-sitter, the
    `lm` extra); without it `codeindex` falls back to path-only cases, so such a test would fail."""
    pytest.importorskip("tree_sitter")
