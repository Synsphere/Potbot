"""PostgreSQL owns application data. Freeze existing exceptions for review."""

import re
from collections import Counter
from pathlib import Path

# Local recovery, private indexes, replay protection, and isolated test worlds.
# Shrinking this inventory is fine. New application state belongs in PostgreSQL.
_CONNECTIONS = {
    "evaluation/model_judge_bench.py": 1,
    "evaluation/workflow_replay.py": 1,
    "security/public.py": 1,
    "tools/browser_gallery.py": 1,
    "tools/queue_transport_worker.py": 2,
    "tools/remote_effect_journal.py": 1,
    "tools/syn_enrollment_ledger.py": 1,
    "tools/workspace_concurrency.py": 1,
}
_TABLES = {
    "security/public.py": {"accepted_public_signatures"},
    "tools/browser_gallery.py": {"browser_evidence_index"},
    "tools/queue_transport_worker.py": {"target", "queue"},
    "tools/remote_effect_journal.py": {"effects", "allocations"},
    "tools/syn_enrollment_ledger.py": {"syn_agent_pledges"},
    "tools/workspace_concurrency.py": {
        "leases",
        "xpra_lease_boots",
        "workspace_image_pins",
        "workspace_image_history",
    },
    "tools/agent_homes.py": {"agent_workspace_groups", "agent_homes"},
    "tools/shared_tool_store.py": {"trusted_shared_tools"},
    "tools/shared_tool_upgrades.py": {"trusted_tool_upgrades", "trusted_tool_release_projections"},
    "evaluation/model_judge_bench.py": {"tasks"},
    "evaluation/workflow_replay.py": {"notes"},
}


def test_postgres_remains_primary_store():
    root = Path(__file__).resolve().parents[2] / "src" / "potbot"
    assert root.is_dir()
    connections: Counter[str] = Counter()
    for path in root.rglob("*.py"):
        name = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        if re.search(
            r"\b(?:import|from)\s+(?:sqlite3|aiosqlite|pysqlite3|apsw)\b|sqlite(?:\+\w+)?://",
            source,
        ):
            assert name in _CONNECTIONS, name
        if "sqlite3" in source:
            connections[name] += len(re.findall(r"\bsqlite3\s*\.\s*connect\s*\(", source))
        if name in _TABLES or "ledger._connect(" in source:
            tables = re.findall(
                r"\bCREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)",
                source,
                re.I,
            )
            assert set(tables) <= _TABLES.get(name, set()), (name, tables)
    assert not connections - Counter(_CONNECTIONS)
