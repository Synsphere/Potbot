"""Render the actual built-in catalogue in Qt against an offline model fixture."""

from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest


def test_dashboard_catalogue_renders_local_variant_identity_without_paths(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --disable-dev-shm-usage")
    monkeypatch.setenv("QT_QUICK_BACKEND", "software")
    qtcore = pytest.importorskip("PySide6.QtCore")
    widgets = pytest.importorskip("PySide6.QtWidgets")
    web = pytest.importorskip("PySide6.QtWebEngineWidgets")

    app = widgets.QApplication.instance() or widgets.QApplication([])
    if not isinstance(app, widgets.QApplication):
        pytest.skip("Qt already has a non-GUI application")
    source = Path(__file__).resolve().parents[2] / "src/potbot/api/dashboard.py"
    assets = runpy.run_path(str(source))
    view = web.QWebEngineView()
    view.show()
    digest = "a" * 64
    variant = {
        "canonical_model": "custom:lo-ra",
        "provider": "ollama",
        "runner_device": "gpu",
        "verification": "operator_configured_verify_on_use",
        "qualified": True,
        "variant": {
            "kind": "lora",
            "backend": "ollama",
            "base_model": "qwen:base",
            "base_manifest_sha256": digest,
            "artifact_sha256": digest,
            "deployment_manifest_sha256": digest,
            "identity_sha256": digest,
            "deployment_manifest_path": "Z:/PRIVATE/manifest",
        },
    }
    rows = [
        {"canonical_model": "stock:base", "role": "reasoning"},
        variant,
        {
            **variant,
            "canonical_model": "custom:checkpoint",
            "runner_device": "cpu",
            "variant": {**variant["variant"], "kind": "checkpoint"},
        },
        {
            **variant,
            "canonical_model": "forged:path",
            "variant": {**variant["variant"], "base_model": "Z:/PRIVATE/model"},
        },
        {**variant, "canonical_model": "STOCK:base"},
    ]
    response = json.dumps(
        {
            "providers": [{"id": "ollama", "label": "Ollama", "configured": True}],
            "local_models": rows,
            "models": [{"provider": "example", "model": "good:model", "text_generation": True}],
        }
    )
    fixture = (
        "window.fetch=async path=>({ok:true,json:async()=>({error:null,"
        f"data:path==='/v1/potbot/models'?{response}:{{items:[],counts:{{}}}}}})}});"
        "window.WebSocket=class{close(){}};"
    )

    def wait_for_signal(attach):
        loop = qtcore.QEventLoop()
        values = []

        def result(value):
            values.append(value)
            loop.quit()

        attach(result)
        if not values:
            qtcore.QTimer.singleShot(20000, loop.quit)
            loop.exec()
        assert values, "The offline dashboard did not complete."
        return values[0]

    try:
        html = (
            assets["DASHBOARD_HTML"]
            .replace('<script src="/assets/dashboard.js" defer></script>', "")
            .replace('<link rel="stylesheet" href="/assets/dashboard.css">', "")
        )
        assert wait_for_signal(
            lambda callback: (
                view.loadFinished.connect(callback),
                view.setHtml(html, qtcore.QUrl.fromLocalFile(str(source))),
            )
        )
        page = view.page()
        launch = (
            fixture
            + assets["DASHBOARD_JS"]
            + "document.getElementById('token').value='fixture-only';"
            "document.getElementById('connect-form').dispatchEvent(new Event('submit'));"
            "true;"
        )
        assert wait_for_signal(lambda callback: page.runJavaScript(launch, callback))
        recorded = wait_for_signal(
            lambda callback: page.runJavaScript(
                """JSON.stringify([...document.querySelectorAll('#models tr')].map(row=>row.textContent))""",
                callback,
            )
        )
        displayed = json.loads(recorded)
        assert len(displayed) == 4
        assert any("stock:base" in row and "qualification required" in row for row in displayed)
        assert any(
            "custom:lo-ra" in row and "LoRA adapter" in row and "Ollama GPU" in row
            for row in displayed
        )
        assert any(
            "custom:checkpoint" in row and "Checkpoint" in row and "Ollama CPU" in row
            for row in displayed
        )
        assert "qwen:base" in recorded and digest in recorded and "verified on use" in recorded
        assert "Z:/PRIVATE" not in recorded and "forged:path" not in recorded
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()
