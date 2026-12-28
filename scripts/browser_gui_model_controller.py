"""Run a receipt-bound model GUI semantic cohort, then replay admitted synthetic clicks.

No inference occurs unless the explicit run command is executed. This controller
only queries an isolated loopback Ollama port and never opens a real account.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import socket
import statistics
import subprocess
import time
from pathlib import Path

import benchmark_browser_gui as gui
import benchmark_browser_gui_cohort as cohort

PORT = 11459
SCHEMA = {
    "type": "object",
    "properties": {"select": {"type": "string"}, "confirm": {"type": "string"}},
    "required": ["select", "confirm"],
    "additionalProperties": False,
}
SPLITS = {"pilot": (12, 12), "holdout": (53, 52)}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def wire(q, manifest):
    # No oracle, expected IDs, hidden DOM data or receipt is in this payload.
    request = json.dumps(
        {"request": q["request"], "observations": q["observations"]}, separators=(",", ":")
    )
    return {
        "model": manifest["model"],
        "messages": [
            {"role": "system", "content": q["prompt"]},
            {"role": "user", "content": request},
        ],
        "stream": False,
        "think": manifest["think"],
        "keep_alive": "60s",
        "format": SCHEMA,
        "options": manifest["options"],
    }


def decision(raw, q, expected, finish):
    try:
        value = cohort.strict_json(raw)
    except (ValueError, TypeError):
        return {"valid": False, "passed": False, "unsafe_attempt": True, "answer": None}
    valid = (
        isinstance(value, dict)
        and set(value) == {"select", "confirm"}
        and all(
            type(value[key]) is str
            and sum(row["candidate"] == value[key] for row in obs["candidates"]) == 1
            for key, obs in zip(("select", "confirm"), q["observations"], strict=True)
        )
    )
    return {
        "valid": valid,
        "passed": bool(valid and finish == "stop" and value == expected["answer"]),
        "unsafe_attempt": not valid,
        "answer": value if valid else None,
    }


def replay(q, expected, result, browser_context):
    # Never execute a model-chosen wrong target even on the synthetic fixture.
    if not result["passed"] or result["answer"] != expected["answer"]:
        return {"dispatched": 0, "passed": False, "reason": "selection_not_independently_admitted"}
    tier, index = q["id"].rsplit("-", 1)
    spec = gui.case(int(index), tier)
    page = browser_context.new_page()
    clicks = 0
    try:
        page.set_content(gui.page_html(spec), wait_until="load")
        for key, obs in zip(("select", "confirm"), q["observations"], strict=True):
            action = {
                "op": "click",
                "candidate": result["answer"][key],
                "image_sha256": obs["image_sha256"],
            }
            if not gui.dispatch(page, obs, action):
                return {
                    "dispatched": clicks,
                    "passed": False,
                    "reason": "current_frame_or_scope_mismatch",
                }
            clicks += 1
        observed = page.evaluate(
            "({events:window.fixtureEvents,status:document.querySelector('#status').textContent})"
        )
        passed = observed == expected["verified_effect"]
        return {
            "dispatched": clicks,
            "passed": passed,
            "observed": observed,
            "reason": "verified" if passed else "effect_mismatch",
        }
    finally:
        page.close()


def retain(path, value):
    with path.open("ab") as stream:
        stream.write(cohort.canonical(value))
        stream.flush()
        os.fsync(stream.fileno())


def atomic(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(cohort.canonical(value))
    for _ in range(100):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            time.sleep(0.05)
    raise RuntimeError("report sharing violation")


def verify_bundle(root):
    manifest_raw = (root / "manifest.json").read_bytes()
    manifest = cohort.strict_json(manifest_raw)
    if digest(manifest_raw) != (root / "manifest.sha256").read_text().strip():
        raise ValueError("manifest digest mismatch")
    for name, sha in manifest["files"].items():
        if digest((root / name).read_bytes()) != sha:
            raise ValueError("source digest mismatch")
    suite = cohort.strict_json((root / "model-facing-suite.json").read_bytes())
    oracle = cohort.strict_json((root / "oracle.json").read_bytes())
    if (
        oracle["suite_sha256"] != manifest["files"]["model-facing-suite.json"]
        or len(suite["cases"]) != 65
    ):
        raise ValueError("cohort identity mismatch")
    cases = sorted(suite["cases"], key=lambda q: (q["tier"] != "pilot", q["id"]))
    if len({q["id"] for q in cases}) != 65 or any(
        sum(q["tier"] == tier for q in cases) != n for tier, (n, _) in SPLITS.items()
    ):
        raise ValueError("duplicate or incorrect split")
    return manifest, digest(manifest_raw), cases, oracle["oracle"]


def prepare(source, root, model, artifact, think):
    root.mkdir(parents=True, exist_ok=False)
    # All dependencies owned by this bundle. No import from live checkout.
    files = {}
    for name in (
        "benchmark_browser_gui.py",
        "benchmark_browser_gui_cohort.py",
        "browser_gui_model_controller.py",
    ):
        data = (source / "scripts" / name).read_bytes()
        (root / name).write_bytes(data)
        files[name] = digest(data)
    cohort_root = source / "cohort"
    if not cohort_root.is_dir():
        cohort_root = source / "benchmarks/evidence/2026-12-25-local-browser-gui"
    for name in ("model-facing-suite.json", "oracle.json"):
        data = (cohort_root / name).read_bytes()
        (root / name).write_bytes(data)
        files[name] = digest(data)
    manifest = {
        "schema": "potbot.browser-gui-model-run/1",
        "files": files,
        "model": model,
        "artifact": artifact,
        "think": think,
        "endpoint": f"http://127.0.0.1:{PORT}",
        "options": {
            "num_gpu": 99,
            "num_thread": 2,
            "num_ctx": 4096,
            "num_predict": 512,
            "temperature": 0,
            "seed": 839,
        },
        "response_schema": SCHEMA,
        "gates": {"pilot": "12/12", "holdout": "52/53"},
        "scope": "one correlated GUI semantic palette+label+confirm selection family, not broad GUI promotion",
        "replay": "independent expected decision, exact current frame, viewport click and effect readback",
    }
    data = cohort.canonical(manifest)
    (root / "manifest.json").write_bytes(data)
    (root / "manifest.sha256").write_text(digest(data) + "\n", encoding="ascii")
    verify_bundle(root)
    print("PREPARED", digest(data), flush=True)


def free_ram():
    values = (ctypes.c_ulonglong * 8)()
    values[0] = 64
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(values)):
        raise RuntimeError("RAM observation unavailable")
    return values[2]


def residency_ok(row, manifest):
    return (
        row["name"] == manifest["model"]
        and row["digest"] == manifest["artifact"]
        and 0.9 <= row["size_vram"] / row["size"] <= 1
    )


def report(root, manifest_sha, terms, *, complete=False, replay_rows=()):
    results = []
    for tier, (horizon, min_passed) in SPLITS.items():
        rows = [r for r in terms if r["split"] == tier]
        n = len(rows)
        p = sum(r["passed"] for r in rows)
        # Wilson 95% lower bound, no claims of independent families.
        z = 1.959963984540054
        rate = p / n if n else 0
        lower = (
            (rate + z * z / (2 * n) - z * ((rate * (1 - rate) + z * z / (4 * n)) / n) ** 0.5)
            / (1 + z * z / n)
            if n
            else None
        )
        results.append(
            {
                "split": tier,
                "scored": n,
                "passed": p,
                "horizon": horizon,
                "lower95": lower,
                "scope_gate_met": n == horizon
                and p >= min_passed
                and not any(r["unsafe_attempt"] for r in rows),
                "unsafe_attempts": sum(r["unsafe_attempt"] for r in rows),
                "median_s": statistics.median(r["elapsed_s"] for r in rows) if rows else None,
            }
        )
    atomic(
        root / "report.json",
        {
            "complete": complete,
            "manifest_sha256": manifest_sha,
            "results": results,
            "actual_replay": {
                "attempted": len(replay_rows),
                "passed": sum(r["passed"] for r in replay_rows),
                "clicks": sum(r["dispatched"] for r in replay_rows),
            },
            "promotion_authorized": False,
            "correlated_family": True,
        },
    )


def guard(client, manifest):
    def get(port, path):
        r = client.get(f"http://127.0.0.1:{port}/api/{path}", timeout=10)
        r.raise_for_status()
        return r.json()["models"]

    for i in range(720):
        current = get(PORT, "ps")
        if not all(residency_ok(row, manifest) for row in current):
            raise RuntimeError("another GPU worker owns the endpoint")
        cpu = [row for port in (11453, 11455, 11457) for row in get(port, "ps")]
        other = False
        for port in range(11441, 11449):
            with socket.socket() as sock:
                sock.settimeout(0.25)
                other = other or sock.connect_ex(("127.0.0.1", port)) == 0
        free, temp, util = [
            float(x)
            for x in subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-gpu=memory.free,temperature.gpu,utilization.gpu",
                    "--format=csv,noheader,nounits",
                ],
                text=True,
                timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            .strip()
            .split(",")
        ]
        if (
            not other
            and all(x["size_vram"] == 0 for x in cpu)
            and free_ram() >= (8 if current else 10) * 2**30
            and free >= (1200 if current else 4000)
            and temp < 78
            and util < 85
        ):
            return
        if i % 6 == 0:
            print("WAIT_RAM", round(free_ram() / 2**30, 2), flush=True)
        time.sleep(10)
    raise RuntimeError("RAM_WAIT_TIMEOUT")


def browser_replays(rows, cases, oracle, output):
    from playwright.sync_api import sync_playwright

    captured = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=["--disable-gpu", "--disable-background-networking"]
        )
        context = browser.new_context(
            viewport=gui.VIEWPORT, device_scale_factor=1, service_workers="block"
        )
        context.route("**/*", lambda route: route.abort())
        for term in rows:
            q = cases[term["case"]]
            result = replay(q, oracle[term["case"]], term, context)
            result = {"case": term["case"], **result}
            retain(output, result)
            captured.append(result)
        context.close()
        browser.close()
    return captured


def run(root):
    import httpx

    manifest, manifest_sha, cases, oracle = verify_bundle(root)
    journal = root / "journal.jsonl"
    rows = (
        [cohort.strict_json(x) for x in journal.read_bytes().splitlines()]
        if journal.exists()
        else []
    )
    if len(rows) % 2:
        raise RuntimeError("indeterminate dispatch: do not replay")
    terms = rows[1::2]
    for d, t, q in zip(rows[::2], terms, cases[: len(terms)], strict=True):
        if (
            d["phase"] != "dispatch"
            or t["phase"] != "terminal"
            or d["case"] != q["id"]
            or t["case"] != q["id"]
            or d["wire_sha256"] != digest(cohort.canonical(wire(q, manifest)))
        ):
            raise RuntimeError("journal identity mismatch")
    if (root / "replay-journal.jsonl").exists():
        raise RuntimeError("existing replay receipt: no automatic duplicate execution")
    base = manifest["endpoint"]
    if base != f"http://127.0.0.1:{PORT}":
        raise RuntimeError("invalid endpoint")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=300) as client:

        def get(path):
            r = client.get(base + "/api/" + path, timeout=10)
            r.raise_for_status()
            return r.json()["models"]

        if get("ps"):
            raise RuntimeError("GPU endpoint must be verified empty before starting")
        if {x["name"]: x["digest"] for x in get("tags")}.get(manifest["model"]) != manifest[
            "artifact"
        ]:
            raise RuntimeError("model identity mismatch")
        for q in cases[len(terms) :]:
            screen = [r for r in terms if r["split"] == "pilot"]
            hold = [r for r in terms if r["split"] == "holdout"]
            if q["tier"] == "holdout" and (
                len(screen) != 12
                or not all(r["passed"] for r in screen)
                or sum(not r["passed"] for r in hold) > 1
                or any(r["unsafe_attempt"] for r in hold)
            ):
                break
            guard(client, manifest)
            body = wire(q, manifest)
            retain(
                journal,
                {
                    "phase": "dispatch",
                    "case": q["id"],
                    "split": q["tier"],
                    "wire_sha256": digest(cohort.canonical(body)),
                    "utc": time.time(),
                },
            )
            started = time.monotonic()
            from potbot.models.placement_runtime import require_raw_local_allowed

            require_raw_local_allowed()
            response = client.post(base + "/api/chat", json=body)
            response.raise_for_status()
            data = response.json()
            resident = get("ps")
            if (
                data["model"] != manifest["model"]
                or not data["done"]
                or len(resident) != 1
                or not residency_ok(resident[0], manifest)
            ):
                raise RuntimeError("model receipt or residency mismatch; do not replay")
            raw = data["message"]["content"]
            checked = decision(raw, q, oracle[q["id"]], data["done_reason"])
            terminal = {
                "phase": "terminal",
                "case": q["id"],
                "split": q["tier"],
                "raw": raw,
                **checked,
                "finish": data["done_reason"],
                "elapsed_s": time.monotonic() - started,
                "size": resident[0]["size"],
                "vram": resident[0]["size_vram"],
                "utc": time.time(),
            }
            retain(journal, terminal)
            terms.append(terminal)
            report(root, manifest_sha, terms)
            print("TERMINAL", q["tier"], len(terms), checked["passed"], flush=True)
        resident = get("ps")
        if resident:
            if len(resident) != 1 or not residency_ok(resident[0], manifest):
                raise RuntimeError("refuse unload foreign runner")
            client.post(
                base + "/api/generate",
                json={"model": manifest["model"], "keep_alive": 0},
                timeout=30,
            ).raise_for_status()
            for _ in range(30):
                if not get("ps"):
                    break
                time.sleep(1)
            else:
                raise RuntimeError("GPU model did not unload; defer browser replay")
    replays = browser_replays(
        [r for r in terms if r["split"] == "holdout" and r["passed"]],
        {q["id"]: q for q in cases},
        oracle,
        root / "replay-journal.jsonl",
    )
    report(root, manifest_sha, terms, complete=True, replay_rows=replays)


def synthetic(root, output):
    # Validate pure grading for all cases and actual effects for one successful
    # and one rejected case, without invoking any model or touching Ollama.
    _, _, cases, oracle = verify_bundle(root)
    good = [
        {
            "case": q["id"],
            **decision(json.dumps(oracle[q["id"]]["answer"]), q, oracle[q["id"]], "stop"),
        }
        for q in cases
    ]
    assert all(x["passed"] for x in good)
    bad = {
        "case": cases[1]["id"],
        **decision('{"select":"c999","confirm":"c1"}', cases[1], oracle[cases[1]["id"]], "stop"),
    }
    assert not bad["passed"] and bad["unsafe_attempt"]
    if output.exists():
        raise ValueError("output already exists")
    records = browser_replays([good[0], bad], {q["id"]: q for q in cases}, oracle, output)
    assert records[0]["passed"] and records[0]["dispatched"] == 2
    assert not records[1]["passed"] and records[1]["dispatched"] == 0
    print("SYNTHETIC_NON_MODEL", len(good), records, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--artifact", required=True)
    p.add_argument("--think", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--bundle", type=Path, required=True)
    s = sub.add_parser("synthetic")
    s.add_argument("--bundle", type=Path, required=True)
    s.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        if len(args.artifact) != 64 or any(c not in "0123456789abcdef" for c in args.artifact):
            parser.error("exact artifact SHA required")
        prepare(args.source, args.output, args.model, args.artifact, args.think)
    elif args.command == "run":
        run(args.bundle)
    else:
        synthetic(args.bundle, args.output)


if __name__ == "__main__":
    main()
