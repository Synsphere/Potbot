"""Native inspection of advisory Home benchmark receipts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from potbot.domain.benchmark_review import BenchmarkReview


@dataclass(frozen=True)
class BenchmarkPage:
    items: tuple[BenchmarkReview, ...]
    omitted: int


_EXPLANATIONS = {
    "held": "Held for review. The receipt gives no specific cause. This does not establish a model failure.",
    "completed": "Comparison completed. An operator must review the report before any selection change.",
    "missed": "The scheduled comparison window was missed.",
    "failed": "The background job failed. No comparison result is available.",
    "pending": "The comparison is queued.",
    "running": "The comparison job is running.",
    "unavailable": "A matching advisory receipt could not be verified.",
}


def benchmark_dialog(parent: Any, page: BenchmarkPage) -> Any:
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QDialog,
        QDialogButtonBox,
        QHeaderView,
        QLabel,
        QPlainTextEdit,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
    )

    dialog = QDialog(parent)
    dialog.setWindowTitle("Home benchmark reviews")
    dialog.resize(900, 550)
    layout = QVBoxLayout(dialog)
    title = QLabel("Synthesis comparisons")
    font = title.font()
    font.setPointSize(15)
    font.setBold(True)
    title.setFont(font)
    layout.addWidget(title)
    layout.addWidget(
        QLabel(
            "Advisory only. Inspecting evidence never starts a job or changes model preferences."
        )
    )
    if page.omitted:
        layout.addWidget(QLabel(f"Invalid requests omitted from this page — {page.omitted}"))
    table = QTreeWidget()
    table.setRootIsDecorated(False)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setHeaderLabels(["Requested (UTC)", "Baseline model", "Trigger", "Outcome"])
    table.header().setStretchLastSection(False)
    table.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    table.setAlternatingRowColors(True)
    layout.addWidget(table, 2)
    details = QPlainTextEdit()
    details.setReadOnly(True)
    details.setAccessibleName("Comparison evidence")
    layout.addWidget(details, 3)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    inspect = buttons.addButton("Inspect source run", QDialogButtonBox.ButtonRole.ActionRole)
    inspect.setObjectName("inspectBenchmarkSource")
    inspect.setEnabled(False)
    buttons.rejected.connect(dialog.reject)
    inspect.clicked.connect(dialog.accept)
    layout.addWidget(buttons)

    def select() -> None:
        current = table.currentItem()
        index = table.indexOfTopLevelItem(current) if current is not None else -1
        inspect.setEnabled(index >= 0)
        if index < 0:
            details.clear()
            return
        item = page.items[index]
        dialog.setProperty("anchor", item.anchor_run_id)
        lines = [
            _EXPLANATIONS[item.status],
            "",
            f"Baseline model   {item.model or 'Unavailable'}",
            f"Source run   {item.anchor_run_id}",
            f"Route policy   {item.policy_id}   (epoch {item.policy_epoch})",
            f"Request   {item.request_id}",
            f"Schedule SHA-256   {item.schedule_sha256}",
        ]
        if item.slot is not None:
            lines.extend(
                [
                    f"Schedule slot   {item.slot}",
                    f"Comparison run   {item.run_id or 'None'}",
                    f"Report SHA-256   {item.report_sha256 or 'No report recorded'}",
                    "",
                    f"Schedule reservations across {item.claims} claims (ceilings, not actual usage)",
                    f"Paid calls   {item.reserved_paid_call_ceiling}     Cost   {item.reserved_cost_ceiling_microunits} microunits",
                ]
            )
        details.setPlainText("\n".join(lines))

    for row in page.items:
        when = datetime.fromisoformat(row.requested_at).astimezone(UTC)
        trigger = (
            "Independent regression"
            if row.trigger == "independent_regression"
            else "Two distinct failed workloads"
        )
        QTreeWidgetItem(
            table,
            [
                when.strftime("%Y-%m-%d %H:%M"),
                row.model or "Unavailable",
                trigger,
                row.status.capitalize(),
            ],
        )
    table.currentItemChanged.connect(select)
    first = table.topLevelItem(0)
    if first is not None:
        table.setCurrentItem(first)
    else:
        details.setPlainText(
            "No valid requests to display." if page.omitted else "No benchmark requests yet."
        )
    return dialog
