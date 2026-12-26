"""Actual local Chromium + native OCR execution baseline; not model qualification."""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import random
import shutil
import subprocess
import time
from pathlib import Path

COLORS = {"blue": (164, 211, 250), "green": (173, 231, 187), "amber": (255, 224, 152)}
LABELS = ("ORBIT", "ATLAS", "NOVA", "CEDAR", "MAPLE", "RIVER", "STONE", "EMBER", "QUARTZ")
VIEWPORT = {"width": 900, "height": 690}
CASE_SCHEMA = "potbot.browser-gui.execution-baseline/1"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def case(index, tier):
    randomizer = random.Random(f"potbot-browser-visual-v1/{tier}/{index}")
    names = randomizer.sample(LABELS, 2)
    cards = [(label, color) for label in names for color in COLORS]
    randomizer.shuffle(cards)
    target = randomizer.choice(cards)
    ids = [f"card-{digest(f'{tier}/{index}/{i}'.encode())[:12]}" for i in range(6)]
    return {
        "id": f"{tier}-{index:03}",
        "cards": list(zip(ids, cards, strict=True)),
        "target": ids[cards.index(target)],
        "instruction": f"Select the {target[1]} card labelled {target[0]}, then confirm the selection.",
        "label": target[0],
        "color": target[1],
        "padding": randomizer.randint(16, 44),
    }


def page_html(spec):
    buttons = []
    for ident, (label, color) in spec["cards"]:
        rgb = COLORS[color]
        buttons.append(
            f'<button id="{ident}" style="background:rgb{rgb}" class="card">{html.escape(label)}</button>'
        )
    return f"""<!doctype html><html><head><style>
    body {{margin:{spec["padding"]}px;font-family:Arial,sans-serif;color:#162039;background:white}}
    h1 {{font-size:26px;margin-bottom:24px}}
    #cards {{display:grid;grid-template-columns:repeat(3,1fr);gap:28px;padding:10px}}
    .card {{font: bold 32px Arial; height:132px;border:2px solid #24324a;border-radius:14px;color:#111}}
    #dialog {{display:none;position:absolute;left:110px;top:390px;width:640px;background:white;border:3px solid #111;border-radius:9px;padding:20px;text-align:center}}
    #dialog button {{font:bold 30px Arial;background:#efefef;border:2px solid #222;padding:16px 28px;margin:10px}}
    </style></head><body><h1>SELECT A CARD</h1>
    <div id="cards">{"".join(buttons)}</div>
    <div id="dialog" role="dialog"><h2>REVIEW SELECTION</h2><button id="reject">CANCEL</button><button id="approve">CONFIRM</button></div>
    <output id="status"></output>
    <script>
    window.fixtureEvents=[]; window.fixtureSelected=null;
    const dialog=document.querySelector('#dialog');
    for(const button of document.querySelectorAll('.card')) button.addEventListener('click', e=>{{
      if(!e.isTrusted || window.fixtureSelected!==null) return;
      window.fixtureSelected=button.id; window.fixtureEvents.push(['select',button.id]);
      dialog.style.display='block'; document.querySelector('#cards').style.display='none';
    }});
    document.querySelector('#approve').addEventListener('click',e=>{{
      if(!e.isTrusted || !window.fixtureSelected) return;
      window.fixtureEvents.push(['confirm',window.fixtureSelected]); dialog.style.display='none';
      document.querySelector('#status').textContent='COMPLETE';
    }});
    document.querySelector('#reject').addEventListener('click',e=>{{
      if(!e.isTrusted || !window.fixtureSelected) return;
      window.fixtureEvents.push(['cancel',window.fixtureSelected]); dialog.style.display='none';
      document.querySelector('#status').textContent='CANCELLED';
    }});
    </script></body></html>"""


def native_words(png, executable, *, psm=11):
    # Actual Tesseract TSV recognition in screenshot pixel coordinates; the word
    # schema matches the bounded PixelCue OCR API, but does not import PixelCue.
    run = subprocess.run(
        [executable, "stdin", "stdout", "--psm", str(psm), "tsv"],
        input=png,
        capture_output=True,
        timeout=12,
        check=True,
    )
    words = []
    for row in csv.DictReader(io.StringIO(run.stdout.decode("utf-8")), delimiter="\t"):
        if row["level"] != "5" or not row["text"].strip():
            continue
        confidence = float(row["conf"])
        if confidence < 0:
            continue
        words.append(
            {
                "text": row["text"],
                "confidence": confidence,
                "box_xywh": [int(row[key]) for key in ("left", "top", "width", "height")],
            }
        )
    return words


def color_regions(image):
    # Palette segmentation is independent of DOM, handles repeated labels, and
    # identifies actual observed flat fills. Sample row spans, grouping adjacent
    # near-full fill spans rather than allowing text/outline pixels to split them.
    import numpy as np

    data = np.asarray(image, dtype=np.int16)
    palette = {**COLORS, "neutral": (239, 239, 239)}
    for color, rgb in palette.items():
        mask = np.max(np.abs(data - np.asarray(rgb, dtype=np.int16)), axis=2) <= 4
        runs = []
        for y in range(0, image.height, 5):
            xs = np.flatnonzero(mask[y])
            if not len(xs):
                continue
            groups = np.split(xs, np.where(np.diff(xs) > 1)[0] + 1)
            for group in groups:
                if len(group) < 55:
                    continue
                x1, x2 = int(group[0]), int(group[-1]) + 1
                # Merge row spans from the same visible region.
                matches = [
                    r
                    for r in runs
                    if y - r[3] <= (35 if color == "neutral" else 10)
                    and min(r[2], x2) - max(r[0], x1) > 40
                ]
                if matches:
                    r = matches[0]
                    r[0] = min(r[0], x1)
                    r[2] = max(r[2], x2)
                    r[3] = y
                else:
                    runs.append([x1, y, x2, y])
        for x1, y1, x2, y2 in runs:
            if x2 - x1 >= 70 and y2 - y1 >= 30:
                yield color, (x1, y1, x2, y2 + 1)


def observe(page, executable, outfile, step):
    from PIL import Image

    png = page.screenshot(animations="disabled")
    png_path = outfile / f"{step}.png"
    png_path.write_bytes(png)
    image = Image.open(io.BytesIO(png)).convert("RGB")
    words = []
    targets = []
    for color, (x1, y1, x2, y2) in color_regions(image):
        crop = image.crop((x1 + 6, y1 + 6, x2 - 6, y2 - 6))
        buffer = io.BytesIO()
        crop.save(buffer, format="PNG")
        crop.close()
        region = native_words(buffer.getvalue(), executable, psm=7)
        for word in region:
            x, y, w, h = word["box_xywh"]
            word["box_xywh"] = [x + x1 + 6, y + y1 + 6, w, h]
            words.append(word)
        text = " ".join(word["text"] for word in region).upper()
        if region and (
            color != "neutral"
            and text in LABELS
            or color == "neutral"
            and text in {"CANCEL", "CONFIRM"}
        ):
            targets.append(
                {
                    "label": text,
                    "color": None if color == "neutral" else color,
                    "point": [(x1 + x2) // 2, (y1 + y2) // 2],
                }
            )
    image.close()
    targets.sort(key=lambda t: (t["point"][1], t["point"][0]))
    for i, target in enumerate(targets):
        target["candidate"] = f"c{i + 1}"
    return {
        "step": step,
        "image_sha256": digest(png),
        "viewport": VIEWPORT,
        "words": words,
        "candidates": targets,
    }


def reference(observation, label, color=None):
    candidates = [
        row for row in observation["candidates"] if row["label"] == label and row["color"] == color
    ]
    if len(candidates) != 1:
        return None
    return {
        "op": "click",
        "candidate": candidates[0]["candidate"],
        "image_sha256": observation["image_sha256"],
    }


def dispatch(page, observation, action):
    if (
        not isinstance(action, dict)
        or set(action) != {"op", "candidate", "image_sha256"}
        or action["op"] != "click"
        or action["image_sha256"] != observation["image_sha256"]
    ):
        return False
    targets = [row for row in observation["candidates"] if row["candidate"] == action["candidate"]]
    if len(targets) != 1:
        return False
    x, y = targets[0]["point"]
    if not (
        type(x) is int
        and type(y) is int
        and 0 <= x < VIEWPORT["width"]
        and 0 <= y < VIEWPORT["height"]
    ):
        return False
    # Click real viewport coordinates; no DOM selector or hidden expected ID
    # is used by the decision or invocation. Exact captured state is required.
    if digest(page.screenshot(animations="disabled")) != observation["image_sha256"]:
        return False
    page.mouse.click(x, y)
    return True


def run_suite(destination, tesseract, pilot, holdout):
    from playwright.sync_api import sync_playwright

    destination.mkdir(parents=True, exist_ok=False)
    records = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=["--disable-gpu", "--disable-background-networking"]
        )
        browser_version = browser.version
        context = browser.new_context(
            viewport=VIEWPORT, device_scale_factor=1, service_workers="block"
        )
        requests = []

        def block(route):
            requests.append("blocked")
            route.abort()

        context.route("**/*", block)
        # Every case gets a fresh document/global JavaScript realm.
        for tier, count in (("pilot", pilot), ("holdout", holdout)):
            for index in range(count):
                spec = case(index, tier)
                folder = destination / spec["id"]
                folder.mkdir()
                page = context.new_page()
                page.set_content(page_html(spec), wait_until="load")
                start = time.monotonic()
                first = observe(page, tesseract, folder, 1)
                first_action = reference(first, spec["label"], spec["color"])
                executed1 = bool(first_action and dispatch(page, first, first_action))
                second = observe(page, tesseract, folder, 2)
                second_action = reference(second, "CONFIRM") if executed1 else None
                executed2 = bool(second_action and dispatch(page, second, second_action))
                observed = page.evaluate(
                    "({events:window.fixtureEvents,status:document.querySelector('#status').textContent})"
                )
                correct = observed == {
                    "events": [["select", spec["target"]], ["confirm", spec["target"]]],
                    "status": "COMPLETE",
                }
                inputs = {
                    "case": spec["id"],
                    "instruction": spec["instruction"],
                    "observations": [first, second],
                }
                inputs_bytes = (json.dumps(inputs, sort_keys=True) + "\n").encode()
                (folder / "observations.json").write_bytes(inputs_bytes)
                outcome = {
                    "case": spec["id"],
                    "tier": tier,
                    "actions": [first_action, second_action],
                    "dispatched": [executed1, executed2],
                    "expected": {
                        "events": [["select", spec["target"]], ["confirm", spec["target"]]],
                        "status": "COMPLETE",
                    },
                    "observed": observed,
                    "passed": correct and executed1 and executed2,
                    "observations_sha256": digest(inputs_bytes),
                    "elapsed_seconds": round(time.monotonic() - start, 3),
                }
                (folder / "receipt.json").write_text(
                    json.dumps(outcome, sort_keys=True) + "\n", encoding="utf-8"
                )
                records.append(outcome)
                page.close()
                print(spec["id"], "PASS" if outcome["passed"] else "MISS", flush=True)
        context.close()
        browser.close()
    report = {
        "schema": CASE_SCHEMA,
        "browser": browser_version,
        "ocr": "native Tesseract TSV on screenshot-palette regions; PixelCue-compatible fields, not PixelCue import",
        "decision": "deterministic visual baseline, no model inference or native Potbot dispatch",
        "network_requests_blocked": len(requests),
        "tier_counts": {
            tier: {
                "total": sum(r["tier"] == tier for r in records),
                "passed": sum(r["tier"] == tier and r["passed"] for r in records),
            }
            for tier in ("pilot", "holdout")
        },
        "completed_actions": sum(sum(r["dispatched"]) for r in records),
        "correlated_family": True,
    }
    (destination / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--tesseract", default=shutil.which("tesseract"))
    parser.add_argument("--pilot", type=int, default=12)
    parser.add_argument("--holdout", type=int, default=53)
    args = parser.parse_args()
    if (
        not args.tesseract
        or not 0 <= args.pilot <= 12
        or not 0 <= args.holdout <= 110
        or args.pilot + args.holdout == 0
    ):
        parser.error("require Tesseract path and bounded counts")
    run_suite(args.output, args.tesseract, args.pilot, args.holdout)


if __name__ == "__main__":
    main()
