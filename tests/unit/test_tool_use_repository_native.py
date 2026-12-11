import os
from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.domain.serialization import content_hash
from potbot.evaluation.repository_fixture import (
    cleanup_repository_fixture,
    create_repository_fixture,
)
from potbot.research.contracts import (
    ResearchAction,
    ResearchCategory,
    ResearchOperation,
    ResearchQuery,
    ResearchScope,
)
from potbot.research.repository import SnapshotResearchAdapter
from potbot.research.tool_feedback import research_tool_feedback
from potbot.tools.repository_snapshot import SnapshotProfile, capture_snapshot


@pytest.mark.skipif(
    os.name != "posix", reason="native repository snapshots require POSIX Git supervision"
)
def test_actual_snapshot_read_preserves_crlf_and_search_requires_full_read(tmp_path):
    fixture = create_repository_fixture(tmp_path)
    try:
        raw = b"\xef\xbb\xbfdef total(values):\r\n    return sum(values)\r\n"
        (fixture.path / "crlf_source.py").write_bytes(raw)
        snapshot = capture_snapshot(
            fixture.path, profile=SnapshotProfile(untracked_paths=("crlf_source.py",))
        )
        workspace, task, state = uuid4(), uuid4(), uuid4()
        scope = ResearchScope(
            workspace, task, uuid4(), uuid4(), uuid4(), state, content_hash("semantics")
        )
        adapter = SnapshotResearchAdapter(
            snapshot, repository_state_id=state, workspace_id=workspace, task_id=task
        )
        query = ResearchQuery(
            category=ResearchCategory.REPOSITORY,
            operation=ResearchOperation.READ_FILE,
            locator="crlf_source.py",
            search_text="whole_file",
            required_identifiers=(),
            expected_observation="complete source",
            decision_effect="choose a scoped repair",
            evidence_requirement="full source digest",
            stopping_condition="source read",
            fallback="record unavailable",
        )
        rows = adapter.inspect(ResearchAction(uuid4(), scope, query))
        assert rows[0].excerpt.encode("utf-8") == raw
        read_view = research_tool_feedback(query.operation, rows)
        assert read_view["guidance"]["complete_file"] is True
        assert read_view["observations"][0]["fingerprint"] == rows[0].fingerprint
        search = replace(query, operation=ResearchOperation.FIND_LITERAL, search_text="sum")
        hits = adapter.inspect(ResearchAction(uuid4(), scope, search))
        search_view = research_tool_feedback(search.operation, hits)
        assert search_view["guidance"]["search_scope_complete"] is True
        assert search_view["guidance"]["complete_file"] is False
        assert "in full" in search_view["guidance"]["next_step"]
    finally:
        cleanup_repository_fixture(fixture)
