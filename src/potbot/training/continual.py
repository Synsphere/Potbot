"""Local opt-in verified-example retention and durable candidate training.

No runtime invocation or routing authority is acquired by recording a candidate.
The operator (or a trusted verifier integration) is the verification boundary.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from potbot.domain.model_specialization import MODEL_ROLES
from potbot.evaluation.offline_model_qualifications import POLICY, _wilson

from .lifecycle import Recipe, _json, _prompt_identity, digest, prepare, run, verify

D = dict[str, Any]
Execute = Callable[[D, Path, Path, Path | None], str]
DIFFICULTIES = tuple(POLICY)
METHODS = {"transformers": {"lora", "qlora", "full"}, "linear-role": {"full"}}


def _encode(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _hash(value: object) -> str:
    return hashlib.sha256(_encode(value).encode()).hexdigest()


def _required(raw: object, keys: set[str]) -> D:
    if not isinstance(raw, dict) or set(raw) != keys:
        raise ValueError(f"Expected fields: {', '.join(sorted(keys))}")
    return raw


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected nonempty text")
    return value


def _sha(value: object) -> str:
    text = _text(value)
    if len(text) != 64 or any(ch not in "0123456789abcdef" for ch in text):
        raise ValueError("Expected lowercase SHA-256")
    return text


def _scope(row: D) -> None:
    _text(row["scope"])
    if row["role"] not in MODEL_ROLES or row["difficulty"] not in DIFFICULTIES:
        raise ValueError("Unknown role or explicit difficulty")


def _file_tree(root: Path) -> str:
    """Pin local files, including tokenizer, by content (not path or size)."""
    if root.is_file():
        return digest(root)
    if not root.is_dir():
        raise ValueError("Local base is unavailable")
    files = {}
    for file in sorted(root.rglob("*")):
        if file.is_symlink():
            raise ValueError("Base checkpoint must be a standalone local copy, without links")
        if file.is_file():
            files[file.relative_to(root).as_posix()] = digest(file)
    if not files:
        raise ValueError("Empty base checkpoint")
    return _hash(files)


def checkpoint_sha256(path: Path) -> str:
    return _file_tree(path.resolve(strict=True))


def _local_path(value: object) -> Path:
    path = Path(_text(value))
    if not path.is_absolute() or "://" in str(value):
        raise ValueError("Expected absolute local path")
    return path.resolve()


def _example(raw: object) -> D:
    row = _required(
        raw,
        {
            "event_id",
            "prompt",
            "completion",
            "role",
            "scope",
            "difficulty",
            "split",
            "lineage_sha256",
            "evidence_sha256",
            "verifier",
            "verification",
            "retention",
            "source",
        },
    ).copy()
    for key in ("event_id", "prompt", "completion", "verifier", "source"):
        _text(row[key])
    for key in ("lineage_sha256", "evidence_sha256"):
        _sha(row[key])
    _scope(row)
    if row["verification"] not in ("human-reviewed", "verified-oracle"):
        raise ValueError("Only externally verified training examples may be retained")
    if row["retention"] not in ("public-synthetic", "owner-authorized-local-training"):
        raise ValueError("Explicit retention and local training permission required")
    if row["split"] not in ("train", "validation", "qualification"):
        raise ValueError("Unknown dataset split")
    return row


def _capability(raw: object) -> D:
    row = _required(
        raw,
        {
            "model",
            "base",
            "base_sha256",
            "role",
            "scope",
            "difficulty",
            "backend",
            "supported_methods",
            "method",
            "recipe",
            "min_new_examples",
            "min_validation_examples",
            "enabled",
        },
    ).copy()
    for key in ("model", "backend", "method"):
        _text(row[key])
    _scope(row)
    _sha(row["base_sha256"])
    methods = row["supported_methods"]
    if (
        not isinstance(methods, list)
        or not methods
        or any(method not in ("lora", "qlora", "full") for method in methods)
        or len(set(methods)) != len(methods)
        or row["method"] not in methods
    ):
        raise ValueError("Selected training method must be declared supported")
    for key in ("min_new_examples", "min_validation_examples"):
        if type(row[key]) is not int or row[key] < 1:
            raise ValueError("Positive example thresholds required")
    if type(row["enabled"]) is not bool or not isinstance(row["recipe"], dict):
        raise ValueError("Invalid capability")
    if row["backend"] in METHODS:
        if row["method"] not in METHODS[row["backend"]]:
            raise ValueError("Method is unimplemented for this backend")
        row["base"] = str(_local_path(row["base"]))
    else:
        _text(row["base"])  # catalogue only, no remote dispatch
    if row["backend"] == "transformers":
        allowed = set(Recipe.__dataclass_fields__) - {
            "base",
            "dataset",
            "output",
            "validation_dataset",
            "method",
        }
        if set(row["recipe"]) - allowed:
            raise ValueError("Training recipe may not override sealed paths or method")
        if "device" not in row["recipe"]:
            raise ValueError("Explicit training device required")
    elif row["backend"] == "linear-role":
        if row["role"] != "classification" or row["recipe"] != {}:
            raise ValueError("Linear classifier requires classification and a fixed empty recipe")
    return row


class Ledger:
    """SQL transactions fence concurrent workers; files are reconstructed from sealed rows."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        ledger_path = self.root / "training.sqlite3"
        # Restrict the new file before SQLite writes any retained text.
        if not ledger_path.exists():
            try:
                fd = os.open(ledger_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        with self._connection() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS examples (
                id TEXT PRIMARY KEY, prompt_id TEXT UNIQUE NOT NULL, lineage TEXT NOT NULL,
                split TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY, example_id TEXT NOT NULL REFERENCES examples(id), body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS capabilities (
                id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, capability TEXT NOT NULL REFERENCES capabilities(id),
                snapshot TEXT NOT NULL, state TEXT NOT NULL, result TEXT,
                created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS qualification (
                job TEXT PRIMARY KEY REFERENCES jobs(id), snapshot TEXT NOT NULL,
                receipt TEXT, evidence TEXT);
            """)
        self.executors: dict[str, Execute] = {
            "transformers": _execute_transformers,
            "linear-role": _execute_linear,
        }
        self.checkers: dict[str, Callable[[Path], str]] = {
            "transformers": _verified_transformer_hash,
            "linear-role": _verified_linear_hash,
        }

    @contextmanager
    def _connection(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.root / "training.sqlite3", timeout=30)
        try:
            with db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def retain(self, raw: object) -> D:
        """Accept an explicit verified event, not a model response or conversation log."""
        row = _example(raw)
        prompt_id = _hash(_prompt_identity(row["prompt"]))
        body = _encode(row)
        example_id = _hash(
            {
                k: row[k]
                for k in (
                    "role",
                    "scope",
                    "difficulty",
                    "prompt",
                    "completion",
                    "split",
                    "lineage_sha256",
                )
            }
        )
        with self._connection(True) as db:
            event = db.execute("SELECT * FROM events WHERE id=?", (row["event_id"],)).fetchone()
            if event:
                if event["body"] != body:
                    raise ValueError("Verification event ID conflict")
                return {"example_id": event["example_id"], "retained": False}
            if db.execute(
                "SELECT 1 FROM examples WHERE lineage=? AND split!=?",
                (row["lineage_sha256"], row["split"]),
            ).fetchone():
                raise ValueError("Lineage cannot cross dataset splits")
            existing = db.execute(
                "SELECT * FROM examples WHERE prompt_id=?", (prompt_id,)
            ).fetchone()
            if existing:
                original = json.loads(existing["body"])
                if any(
                    original[k] != row[k]
                    for k in (
                        "completion",
                        "role",
                        "scope",
                        "difficulty",
                        "split",
                        "lineage_sha256",
                        "retention",
                    )
                ):
                    raise ValueError("Conflicting normalized prompt, label, split or lineage")
                example_id = existing["id"]
            else:
                db.execute(
                    "INSERT INTO examples VALUES (?, ?, ?, ?, ?)",
                    (example_id, prompt_id, row["lineage_sha256"], row["split"], body),
                )
            db.execute("INSERT INTO events VALUES (?, ?, ?)", (row["event_id"], example_id, body))
            return {"example_id": example_id, "retained": existing is None}

    def retain_checked_case(self, raw: object) -> D:
        """Adapter for development-only deterministic verifier results.

        The trusted caller supplies the public synthetic case and gives explicit
        retention permission. This adapter rechecks the rubric, not a claimed score.
        """
        value = _required(
            raw,
            {
                "case",
                "case_sha256",
                "response",
                "event_id",
                "scope",
                "difficulty",
                "retention",
                "source",
            },
        )
        case = value["case"]
        required = {"id", "role", "task", "grader", "expected", "split"}
        if (
            not isinstance(case, dict)
            or not required <= set(case)
            or set(case) - required - {"context"}
        ):
            raise ValueError("Invalid development RoleCase document")
        _text(case["id"])
        _text(case["task"])
        if len(case["id"]) > 128 or len(case["task"]) > 16000:
            raise ValueError("Development case exceeds bounds")
        if (
            case["split"] != "development"
            or case["grader"] not in ("exact_text", "json_exact")
            or value["case_sha256"] != _hash(value["case"])
            or value["retention"] != "public-synthetic"
        ):
            raise ValueError(
                "Only pinned public synthetic development cases with exact rubrics are retained"
            )
        response = _text(value["response"])
        expected = case["expected"]
        # The exact subset of the benchmark rubric, without importing provider
        # dependencies. Reject duplicate keys and nonfinite JSON, as the
        # benchmark exact-JSON grader requires.
        if case["grader"] == "exact_text":
            passed = (
                isinstance(expected, str)
                and response.strip().casefold() == expected.strip().casefold()
            )
        else:
            passed = isinstance(expected, (dict, list)) and _encode(_json(response)) == _encode(
                expected
            )
        if not passed:
            raise ValueError("Independent deterministic rubric did not verify the response")
        # Preserve the exact verified completion format, rather than accepting
        # an ungraded explanation or treating a successful shape check as truth.
        return self.retain(
            {
                "event_id": value["event_id"],
                "prompt": case["task"],
                "completion": response,
                "role": case["role"],
                "scope": value["scope"],
                "difficulty": value["difficulty"],
                "split": "train",
                "lineage_sha256": _hash(
                    {"role": case["role"], "task": case["task"], "context": case.get("context")}
                ),
                "evidence_sha256": _hash({"case": value["case"], "response": response}),
                "verifier": "potbot.continual.exact-rubric:" + case["grader"],
                "verification": "verified-oracle",
                "retention": value["retention"],
                "source": value["source"],
            }
        )

    def register(self, raw: object) -> D:
        row = _capability(raw)
        if row["backend"] in METHODS:
            base = Path(row["base"])
            if base.is_dir() and self.root.is_relative_to(base):
                raise ValueError("Training store must be outside base checkpoint")
            if base.exists() and checkpoint_sha256(base) != row["base_sha256"]:
                raise ValueError("Base checkpoint SHA-256 mismatch")
        ident = _hash(row)
        with self._connection(True) as db:
            db.execute("INSERT OR IGNORE INTO capabilities VALUES (?, ?)", (ident, _encode(row)))
        return {"capability_id": ident, "backend_implemented": row["backend"] in self.executors}

    def _rows(self, db: sqlite3.Connection, cap: D, split: str) -> list[D]:
        result = []
        for item in db.execute("SELECT id,body FROM examples WHERE split=? ORDER BY id", (split,)):
            row = json.loads(item["body"])
            if all(row[key] == cap[key] for key in ("role", "scope", "difficulty")):
                result.append({"id": item["id"], **row})
        return result

    @staticmethod
    def dependencies_available(cap: D) -> bool:
        packages = {
            "transformers": ["torch", "transformers", "peft", "accelerate", "safetensors"],
            "linear-role": ["sklearn", "numpy", "scipy"],
        }.get(cap["backend"], [])
        if cap["method"] == "qlora":
            packages.append("bitsandbytes")
        return all(importlib.util.find_spec(name) is not None for name in packages)

    def plan(self) -> list[D]:
        results = []
        with self._connection(True) as db:
            for stored in db.execute("SELECT * FROM capabilities ORDER BY id").fetchall():
                ident, cap = stored["id"], json.loads(stored["body"])
                result: D = {"capability_id": ident, "model": cap["model"]}
                existing = db.execute(
                    "SELECT * FROM jobs WHERE capability=? ORDER BY rowid DESC LIMIT 1", (ident,)
                ).fetchone()
                train = self._rows(db, cap, "train")
                validation = self._rows(db, cap, "validation")
                prior = (
                    {row["id"] for row in json.loads(existing["snapshot"])["train"]}
                    if existing
                    else set()
                )
                new = sum(row["id"] not in prior for row in train)
                if not cap["enabled"]:
                    state = "disabled"
                elif cap["backend"] not in self.executors:
                    state = "unsupported_backend"
                elif existing and existing["state"] in ("queued", "running"):
                    state = existing["state"]
                    result["job_id"] = existing["id"]
                elif not Path(cap["base"]).exists():
                    state = "base_unavailable"
                elif not self.dependencies_available(cap):
                    state = "backend_dependencies_unavailable"
                elif (
                    new < cap["min_new_examples"]
                    or len(validation) < cap["min_validation_examples"]
                ):
                    state = "awaiting_examples"
                else:
                    snapshot = {
                        "capability_id": ident,
                        "capability": cap,
                        "train": train,
                        "validation": validation,
                    }
                    job_id = _hash(snapshot)
                    db.execute(
                        "INSERT INTO jobs (id, capability, snapshot, state) VALUES (?, ?, ?, 'queued')",
                        (job_id, ident, _encode(snapshot)),
                    )
                    state, result["job_id"] = "queued", job_id
                results.append(
                    {
                        **result,
                        "state": state,
                        "new_training_examples": new,
                        "validation_examples": len(validation),
                    }
                )
        return results

    def execute(self, job_id: str) -> D:
        _sha(job_id)
        with self._connection(True) as db:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if job is None or job["state"] != "queued":
                raise ValueError(
                    "Only a queued job can be claimed; interrupted running jobs are not replayed"
                )
            db.execute("UPDATE jobs SET state='running' WHERE id=?", (job_id,))
            snapshot = json.loads(job["snapshot"])
        work = self.root / "runs" / job_id
        try:
            if _hash(snapshot) != job_id:
                raise ValueError("Sealed job snapshot mismatch")
            cap = snapshot["capability"]
            if checkpoint_sha256(Path(cap["base"])) != cap["base_sha256"]:
                raise ValueError("Base checkpoint changed after registration")
            work.mkdir(mode=0o700, parents=True, exist_ok=False)
            (work / "snapshot.json").write_text(_encode(snapshot), encoding="utf-8")
            train, validation = work / "train.jsonl", work / "validation.jsonl"
            for path, split in ((train, "train"), (validation, "validation")):
                path.write_text(
                    "".join(
                        _encode({"prompt": row["prompt"], "completion": row["completion"]}) + "\n"
                        for row in snapshot[split]
                    ),
                    encoding="utf-8",
                )
            output = work / "candidate"
            artifact = self.executors[cap["backend"]](cap, output, train, validation)
            if checkpoint_sha256(Path(cap["base"])) != cap["base_sha256"]:
                raise ValueError("Base checkpoint changed during training")
            if self.checkers[cap["backend"]](output) != artifact:
                raise ValueError("Candidate artifact pin mismatch")
            result: D = {
                "output": str(output),
                "artifact_sha256": _sha(artifact),
                "qualification_required": True,
                "routing_authority": False,
            }
            state = "completed"
        except Exception as exc:
            # Never automatically replay a possibly started trainer or expose its example text in status.
            result = {"error_type": type(exc).__name__, "routing_authority": False}
            state = "failed"
            with self._connection(True) as db:
                db.execute(
                    "UPDATE jobs SET state=?, result=? WHERE id=? AND state='running'",
                    (state, _encode(result), job_id),
                )
            raise
        with self._connection(True) as db:
            db.execute(
                "UPDATE jobs SET state=?, result=? WHERE id=? AND state='running'",
                (state, _encode(result), job_id),
            )
        return {"job_id": job_id, "state": state, **result}

    def abandon(self, job_id: str) -> None:
        """Operator attests the interrupted process is stopped; never replay that identity."""
        with self._connection(True) as db:
            cursor = db.execute(
                "UPDATE jobs SET state='failed',result=? WHERE id=? AND state='running'",
                (_encode({"error_type": "operator_abandoned", "routing_authority": False}), job_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Only a running job can be abandoned")

    def status(self) -> D:
        with self._connection() as db:
            return {
                "examples": {
                    row[0]: row[1]
                    for row in db.execute("SELECT split,count(*) FROM examples GROUP BY split")
                },
                "capabilities": [
                    {"id": row["id"], **json.loads(row["body"])}
                    for row in db.execute("SELECT * FROM capabilities")
                ],
                "jobs": [
                    {
                        "id": row["id"],
                        "capability": row["capability"],
                        "state": row["state"],
                        "result": json.loads(row["result"]) if row["result"] else None,
                        "created": row["created"],
                    }
                    for row in db.execute("SELECT * FROM jobs ORDER BY rowid")
                ],
                "qualification": [
                    {
                        "job": row["job"],
                        "sealed": True,
                        "receipt": json.loads(row["receipt"]) if row["receipt"] else None,
                    }
                    for row in db.execute("SELECT * FROM qualification")
                ],
                "routing_authority": False,
            }

    def cycle(self, events: object = None, *, plan_only: bool = False) -> D:
        """Re-ingest a trusted event batch idempotently, then plan/execute."""
        intake = []
        if events is not None:
            if not isinstance(events, list):
                raise ValueError("Expected a trusted batch of reviewed or checked event documents")
            for value in events:
                envelope = _required(value, {"kind", "event"})
                kind = envelope["kind"]
                if kind == "reviewed":
                    intake.append(self.retain(envelope["event"]))
                elif kind == "checked":
                    intake.append(self.retain_checked_case(envelope["event"]))
                else:
                    raise ValueError("Unknown verification event kind")
        planned = self.plan()
        results = []
        if not plan_only:
            for row in planned:
                if row["state"] == "queued":
                    try:
                        results.append(self.execute(row["job_id"]))
                    except Exception as exc:
                        results.append({"job_id": row["job_id"], "error_type": type(exc).__name__})
        return {
            "intake": intake,
            "planned": planned,
            "executions": results,
            "routing_authority": False,
        }

    def seal_qualification(self, job_id: str) -> D:
        """Freeze independent exact-answer examples for an external evaluator."""
        with self._connection(True) as db:
            job = db.execute(
                "SELECT * FROM jobs WHERE id=? AND state='completed'", (job_id,)
            ).fetchone()
            if job is None:
                raise ValueError("A completed candidate is required")
            cap = json.loads(job["snapshot"])["capability"]
            result = json.loads(job["result"])
            if self.checkers[cap["backend"]](Path(result["output"])) != result["artifact_sha256"]:
                raise ValueError("Candidate artifact changed")
            existing = db.execute(
                "SELECT snapshot FROM qualification WHERE job=?", (job_id,)
            ).fetchone()
            if existing:
                snapshot = json.loads(existing["snapshot"])
            else:
                rows = self._rows(db, cap, "qualification")
                if cap["backend"] == "linear-role":
                    from .linear_role import corpus

                    original_prompts = {
                        _prompt_identity(text) for text, _ in corpus(Path(cap["base"]))
                    }
                    if any(_prompt_identity(row["prompt"]) in original_prompts for row in rows):
                        raise ValueError("Qualification overlaps original classifier corpus")
                horizon, _ = POLICY[cap["difficulty"]]
                used_lineages = {
                    row["lineage_sha256"]
                    for prior in db.execute("SELECT snapshot FROM qualification")
                    for row in json.loads(prior["snapshot"])["rows"]
                }
                rows = [row for row in rows if row["lineage_sha256"] not in used_lineages]
                # Count independent lineages, not paraphrases from one case family.
                distinct = {}
                for row in rows:
                    distinct.setdefault(row["lineage_sha256"], row)
                if len(distinct) < horizon:
                    raise ValueError(
                        f"Independent qualification requires {horizon} fresh retained lineages"
                    )
                rows = list(distinct.values())[:horizon]
                snapshot = {
                    "job": job_id,
                    "artifact_sha256": result["artifact_sha256"],
                    "role": cap["role"],
                    "scope": cap["scope"],
                    "difficulty": cap["difficulty"],
                    "rows": rows,
                }
                db.execute(
                    "INSERT INTO qualification (job,snapshot) VALUES (?,?)",
                    (job_id, _encode(snapshot)),
                )
            # Deliberately omit reference labels from evaluator export.
            return {
                "suite_sha256": _hash(snapshot),
                "artifact_sha256": snapshot["artifact_sha256"],
                "cases": [{"id": row["id"], "prompt": row["prompt"]} for row in snapshot["rows"]],
            }

    def record_qualification(self, job_id: str, raw: object) -> D:
        receipt = _required(raw, {"artifact_sha256", "suite_sha256", "evaluator", "responses"})
        _text(receipt["evaluator"])
        with self._connection(True) as db:
            record = db.execute("SELECT * FROM qualification WHERE job=?", (job_id,)).fetchone()
            if record is None:
                raise ValueError("Freeze a qualification suite first")
            snapshot = json.loads(record["snapshot"])
            job = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            cap, result = json.loads(job["snapshot"])["capability"], json.loads(job["result"])
            if (
                receipt["artifact_sha256"] != snapshot["artifact_sha256"]
                or receipt["suite_sha256"] != _hash(snapshot)
                or self.checkers[cap["backend"]](Path(result["output"]))
                != result["artifact_sha256"]
            ):
                raise ValueError("Qualification identity mismatch")
            rows = {row["id"]: row["completion"] for row in snapshot["rows"]}
            responses = receipt["responses"]
            if (
                not isinstance(responses, dict)
                or set(responses) != set(rows)
                or any(not isinstance(x, str) for x in responses.values())
            ):
                raise ValueError("Exactly one response per frozen case is required")
            passed = sum(responses[key] == expected for key, expected in rows.items())
            count = len(rows)
            lower = _wilson(passed, count)
            report = {
                "artifact_sha256": result["artifact_sha256"],
                "suite_sha256": _hash(snapshot),
                "evidence_sha256": _hash(receipt),
                "evaluator": receipt["evaluator"],
                "passed": passed,
                "count": count,
                "wilson_lower_95": lower,
                "role": cap["role"],
                "scope": cap["scope"],
                "difficulty": cap["difficulty"],
                "gate_passed": lower >= POLICY[cap["difficulty"]][1],
                "routing_authority": False,
            }
            if record["receipt"] and json.loads(record["receipt"]) != report:
                raise ValueError(
                    "Qualification receipt already sealed; do not repeat against this suite"
                )
            db.execute(
                "UPDATE qualification SET receipt=?, evidence=? WHERE job=?",
                (_encode(report), _encode(receipt), job_id),
            )
            return report


def _verified_transformer_hash(output: Path) -> str:
    verify(output)
    return _file_tree(output)


def _execute_transformers(cap: D, output: Path, train: Path, validation: Path | None) -> str:
    recipe = output.parent / "recipe.json"
    recipe.write_text(
        _encode(
            {
                **cap["recipe"],
                "base": cap["base"],
                "method": cap["method"],
                "output": str(output),
                "dataset": str(train),
                "validation_dataset": str(validation) if validation else None,
            }
        ),
        encoding="utf-8",
    )
    run(prepare(recipe))
    return _verified_transformer_hash(output)


def _execute_linear(cap: D, output: Path, train: Path, validation: Path | None) -> str:
    from .linear_role import fit

    fit(Path(cap["base"]), output, train, validation)
    return _verified_linear_hash(output)


def _verified_linear_hash(output: Path) -> str:
    from .linear_role import verify_candidate

    verify_candidate(output)
    return _file_tree(output)
