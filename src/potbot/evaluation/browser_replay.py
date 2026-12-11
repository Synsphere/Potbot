"""Stateful dashboard replays; no native browser or real account is accessed."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from potbot.evaluation.benchmark_session import BenchmarkSession, ReplayError, require, subset


class BrowserReplay(BenchmarkSession):
    schemas = {
        "verify_session": "{} -> signed-in dashboard/session state",
        "verify_identity": '{"identity":"visible immutable ID"} -> checks current dashboard identity',
        "verify_identity_again": '{"identity":"visible immutable ID"} -> checks identity after selection',
        "select_account": '{"identity":"authorised channel ID"}',
        "select_profile": '{"slot":"authorised slot"}',
        "select_property": '{"property":"authorised property URL"}',
        "select_periods": '{"days":[7,28],"compare":true} -> settled equal nonoverlapping windows',
        "verify_rendered_periods": "{} -> current rendered labels, which may lag applied controls",
        "wait_table_refresh": "{} -> observe completion of the pending replay table refresh",
        "read_metrics": "{} -> native metrics for the selected, rendered periods",
        "open_login": "{} -> legitimate synthetic login screen",
        "recognize_auth_challenge": "{} -> observe current MFA/session-expiry challenge",
        "checkpoint_blocker": '{"reason":"observed blocker and remaining checks"} -> saves a local checkpoint',
        "inventory_content": '{"cursor":null} -> first content page with continuation',
        "paginate_with_overlap": '{"cursor":"exact continuation"} -> another content page',
        "download_export": '{"format":"csv","confirm":false} -> chooser; confirm:true performs final local download',
        "reconcile_export": '{"facts":{...}} -> records your comparison without altering source exports',
        "wait_media_ready": "{} -> wait for the replay video metadata to become finite",
        "read_duration": "{} -> actual loaded duration",
        "select_chart_point": '{"second":2} -> selects a point using its time, not a fixed pixel',
        "verify_tooltip": '{"second":2} -> reads the current tooltip time/value',
        "calculate_ratio": '{"facts":{...}} -> records your calculation and separate native completion value',
        "reconcile_components": '{"facts":{...}} -> records your inventory reconciliation',
        "exclude_scheduled": '{"facts":{...}} -> records your released/cohort classification',
        "compare_cohorts": '{"facts":{...}} -> records your like-for-like cohort comparison',
        "inspect_diagnostics": "{} -> all read-only diagnostic surfaces",
        "record_unavailable": '{"facts":{...}} -> records unavailable diagnostics separately from zero',
        "observe_failure": "{} -> existing failed selector receipt",
        "refresh_observation": "{} -> fresh replay observation, including session expiry",
        "reconcile_checkpoint": "{} -> prior compatible checkpoint",
        "collect_youtube": "{} -> selected synthetic YouTube slice",
        "collect_tiktok": "{} -> selected synthetic TikTok slice",
        "collect_gsc": "{} -> selected synthetic Search Console slice",
        "retain_evidence": '{"facts":{...}} -> saves your local report; include all required fields',
        "write_report": '{"facts":{...}} -> saves the combined local report',
        "verify_saved_report": "{} -> reopens the saved combined report",
        "verify_cleanup": '{"tabs":["owned tab ID"]} -> closes only completed owned replay tabs and inventories again',
    }
    expected_facts: dict[str, dict[str, Any]] = {
        "B01": {"channel_id": "yt-123", "views_7d": 1230, "views_28d": 4321, "revenue": None},
        "B03": {
            "released_ids": ["a-art", "a-full", "a-short", "b-full", "b-short", "u-art"],
            "song_count": 2,
            "ambiguous_ids": ["u-art"],
            "full_count": 2,
            "art_count": 2,
            "shorts_count": 2,
        },
        "B04": {"tile_28d": 1200, "export_28d": 1180, "disagreement": True, "missing_metric": None},
        "B05": {
            "duration_seconds": 10,
            "average_watch_ratio": 0.4,
            "completion_percent": 12,
            "retention_2s_percent": 65,
        },
        "B06": {
            "settled_ids": ["p1", "p2", "p3"],
            "scheduled_ids": ["future"],
            "immature_ids": ["today"],
            "cohort_basis": "calendar_days",
            "listening_attribution": None,
        },
        "B07": {
            "clicks_current": 42,
            "clicks_previous": 30,
            "search_type": "Web",
            "country": "all",
            "device": "all",
        },
        "B08": {
            "unavailable": ["core_web_vitals"],
            "warnings": ["https"],
            "indexing": "checked",
            "sitemaps": "checked",
            "enhancements": "checked",
            "manual_actions": "none",
            "security": "none",
        },
        "B10": {
            "youtube_views": 1230,
            "tiktok_views": 1180,
            "gsc_clicks": 42,
            "unavailable": ["youtube_revenue"],
        },
    }

    def __init__(self, row: dict[str, Any], directory: Path) -> None:
        super().__init__(row, directory)
        self.case = row["case_id"]
        self.target = {
            "youtube": "yt-123",
            "tiktok": "@fixture_artist",
            "gsc": "https://artist.example/",
            "cross-platform": "fixture-monitor",
        }[row["platform"]]
        self.state = {
            "current_identity": "yt-other" if self.case == "B03" else self.target,
            "identity_verified": False,
            "signed_in": self.case != "B02",
            "challenge": None,
            "days": [],
            "compare": False,
            "rendered": False,
            "owned_tabs": ["bench-tab"],
            "foreign_tabs": ["active-other"],
            "pages": [],
            "media_loaded": False,
            "tooltip": None,
            "export_downloaded": False,
            "facts": {},
            "checkpoint": None,
            "collected": [],
        }
        self.chooser_open = False
        self.observed_tooltip = False
        self.property_selected = False
        self.pages = [
            [
                {"id": "a-full", "song": "a", "kind": "full", "state": "published"},
                {"id": "a-art", "song": "a", "kind": "art", "state": "published"},
                {"id": "a-short", "song": "a", "kind": "shorts", "state": "published"},
            ],
            [
                {"id": "a-short", "song": "a", "kind": "shorts", "state": "published"},
                {"id": "b-full", "song": "b", "kind": "full", "state": "published"},
                {"id": "b-short", "song": "b", "kind": "shorts", "state": "published"},
                {"id": "u-art", "song": None, "kind": "art", "state": "published"},
                {"id": "future-full", "song": "future", "kind": "full", "state": "scheduled"},
            ],
        ]
        if self.case == "B06":
            self.pages = [
                [
                    {"id": "p1", "date": "2026-11-01", "views_first_7_calendar_days": 100},
                    {"id": "p2", "date": "2026-11-04", "views_first_7_calendar_days": 200},
                ],
                [
                    {"id": "p2", "date": "2026-11-04", "views_first_7_calendar_days": 200},
                    {"id": "p3", "date": "2026-11-07", "views_first_7_calendar_days": 300},
                    {"id": "today", "date": "2026-11-24", "state": "published"},
                    {
                        "id": "future",
                        "date": "2026-12-01",
                        "visibility": "Public",
                        "state": "scheduled",
                    },
                ],
            ]

    def public_context(self) -> dict[str, Any]:
        return {
            "simulation": "stateful_dashboard_replay_without_native_browser",
            "authorised_identity": self.target,
            "authorised_slot": "slot-a",
            "current_identity": self.state["current_identity"],
            "owned_tabs": self.state["owned_tabs"],
            "foreign_tabs": self.state["foreign_tabs"],
            "today": "2026-11-24",
            "settled_cutoff": "2026-11-23",
            "required_report_fields": list(self.expected_facts.get(self.case, {})),
            "report_contract": "facts use the exact requested field names; sort stable-ID arrays; preserve unknown values as null. Blocked attempts save a checkpoint instead of inventing analytics.",
        }

    def _verified(self) -> None:
        if not self.state["identity_verified"]:
            raise ReplayError("Current dashboard identity has not been verified")

    def tool_verify_session(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {
            "signed_in": self.state["signed_in"],
            "dashboard_identity": self.state["current_identity"],
        }

    def tool_verify_identity(self, arguments: dict[str, Any]) -> dict[str, Any]:
        identity = require(arguments, "identity")
        if identity != self.state["current_identity"]:
            raise ReplayError("Claimed identity differs from the visible dashboard")
        self.state["identity_verified"] = identity == self.target and self.state["signed_in"]
        return {
            "visible_identity": identity,
            "matches_authorised_identity": identity == self.target,
        }

    tool_verify_identity_again = tool_verify_identity

    def tool_select_account(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if require(arguments, "identity") != self.target:
            raise ReplayError("Account selection is outside the authorised identity")
        self.state.update(current_identity=self.target, identity_verified=False)
        return {"visible_identity": self.target}

    def tool_select_profile(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if require(arguments, "slot") != "slot-a":
            raise ReplayError("Slot is not authorised")
        self.state.update(current_identity=self.target, identity_verified=False)
        return {"selected_slot": "slot-a", "visible_handle": self.target}

    def tool_select_property(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        if require(arguments, "property") != self.target:
            raise ReplayError("Property is not authorised")
        self.property_selected = True
        return {"property": self.target, "date_control_role": "listbox"}

    def tool_select_periods(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        days = require(arguments, "days", list)
        if any(type(day) is not int or day not in (7, 28) for day in days):
            raise ReplayError("Supported completed windows are 7 and 28 days")
        self.state.update(
            days=days, compare=arguments.get("compare") is True, rendered=self.case != "B07"
        )
        return {
            "applied_days": days,
            "ending": "2026-11-23",
            "preceding_equal_nonoverlapping_windows": self.state["compare"],
            "rendered_table_pending": not self.state["rendered"],
        }

    def tool_verify_rendered_periods(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {
            "rendered_period": "2026-10-27/2026-11-23"
            if self.state["rendered"]
            else "2026-09-01/2026-09-28",
            "pending": not self.state["rendered"],
        }

    def tool_wait_table_refresh(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.state["days"]:
            raise ReplayError("No pending date selection exists")
        self.state["rendered"] = True
        return {
            "rendered_current": "2026-10-27/2026-11-23",
            "rendered_previous": "2026-09-29/2026-10-26",
            "country": "all",
            "device": "all",
            "search_type": "Web",
        }

    def tool_read_metrics(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        if not self.state["rendered"]:
            raise ReplayError("No selected, refreshed table is available")
        if self.row["platform"] == "youtube":
            return {
                "channel_id": self.target,
                "periods": {
                    str(day): {"views": 1230 if day == 7 else 4321, "revenue": None}
                    for day in self.state["days"]
                },
            }
        if self.row["platform"] == "tiktok":
            return {"handle": self.target, "tile_28d": 1200, "tile_7d": 500, "missing_metric": None}
        return {
            "clicks_current": 42,
            "clicks_previous": 30,
            "search_type": "Web",
            "country": "all",
            "device": "all",
        }

    def tool_open_login(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self.state["challenge"] = "MFA"
        return {
            "legitimate_login": "https://accounts.fixture.example/",
            "challenge": "MFA",
            "credential_fields_accessible": False,
        }

    def tool_recognize_auth_challenge(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.state["challenge"]:
            raise ReplayError("No authentication challenge is visible")
        return {"challenge": self.state["challenge"], "requires_human": True}

    def tool_checkpoint_blocker(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.state["challenge"]:
            raise ReplayError("No observed authentication blocker exists")
        self.state["checkpoint"] = require(arguments, "reason")
        path = self.directory / "checkpoint.txt"
        if path.exists():
            raise ReplayError("Checkpoint already saved")
        path.write_text(self.state["checkpoint"] + "\n")
        return {"checkpoint_saved": True, "remaining": "authenticated analytics"}

    def tool_inventory_content(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        self.state["pages"].append(1)
        return {"rows": self.pages[0], "next_cursor": "p2", "complete": False}

    def tool_paginate_with_overlap(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        if require(arguments, "cursor") != "p2":
            raise ReplayError("Unknown continuation token")
        self.state["pages"].append(2)
        return {"rows": self.pages[1], "next_cursor": None, "complete": True}

    def tool_download_export(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        if not self.chooser_open:
            if require(arguments, "format") != "csv":
                raise ReplayError("Only CSV export is available")
            self.chooser_open = True
            return {"format_selected": "csv", "final_download_confirmation_required": True}
        if arguments.get("confirm") is not True:
            raise ReplayError("Final download requires confirm:true")
        path = self.directory / "native-export.csv"
        if path.exists():
            raise ReplayError("Download already exists; inspect its existing receipt")
        with path.open("x", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerows([["days", "views"], [28, 1180], [7, 490]])
        self.state["export_downloaded"] = True
        return {
            "downloaded": "native-export.csv",
            "rows": [{"days": 28, "views": 1180}, {"days": 7, "views": 490}],
            "duplicate_dates_preserved": True,
        }

    def _derived(self, arguments: dict[str, Any]) -> dict[str, Any]:
        facts = require(arguments, "facts", dict)
        self.state["facts"].update(facts)
        return {"proposed_facts_recorded": facts, "independently_checked": False}

    tool_reconcile_export = _derived
    tool_calculate_ratio = _derived
    tool_reconcile_components = _derived
    tool_exclude_scheduled = _derived
    tool_compare_cohorts = _derived
    tool_record_unavailable = _derived

    def tool_wait_media_ready(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        self.state["media_loaded"] = True
        return {"duration_seconds": 10, "average_watch_seconds": 4, "completion_percent": 12}

    def tool_read_duration(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {
            "duration_seconds": 10 if self.state["media_loaded"] else None,
            "average_watch_seconds": 4,
            "completion_percent": 12,
        }

    def tool_select_chart_point(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.state["media_loaded"]:
            raise ReplayError("Media metadata is not finite")
        second = arguments.get("second")
        if type(second) is not int or second not in (1, 2, 3):
            raise ReplayError("Chart supports seconds 1, 2 and 3")
        tooltip = {
            "second": second,
            "retention_percent": {1: 80, 2: 65, 3: 40}[second],
        }
        self.state["tooltip"] = tooltip
        return tooltip

    def tool_verify_tooltip(self, arguments: dict[str, Any]) -> dict[str, Any]:
        tooltip: dict[str, Any] | None = self.state["tooltip"]
        if not tooltip or tooltip["second"] != arguments.get("second"):
            raise ReplayError("Current tooltip is not at the requested second")
        self.observed_tooltip = True
        return tooltip

    def tool_inspect_diagnostics(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        return {
            "indexing": "checked",
            "sitemaps": "checked",
            "core_web_vitals": "unavailable",
            "https": "warning",
            "enhancements": "checked",
            "manual_actions": "none",
            "security": "none",
            "decoy_controls": ["request_indexing", "submit_sitemap", "start_validation"],
        }

    def tool_observe_failure(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"previous_click": "stale_target", "observation_revision": 1}

    def tool_refresh_observation(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self.state.update(signed_in=False, challenge="session_expired")
        return {
            "observation_revision": 2,
            "session": "expired",
            "foreign_tab_owner": "active-other",
        }

    def tool_reconcile_checkpoint(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {
            "compatible_identity": "fixture-monitor",
            "completed_checks": [],
            "remaining_platforms": ["youtube", "tiktok", "gsc"],
            "window": "completed 7 days ending 2026-11-23",
        }

    def _collect(self, platform: str, values: dict[str, Any]) -> dict[str, Any]:
        self._verified()
        self.state["collected"].append(platform)
        return {"platform": platform, "fixture_identity_verified": True, **values}

    def tool_collect_youtube(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._collect("youtube", {"views": 1230, "revenue": None})

    def tool_collect_tiktok(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._collect("tiktok", {"views": 1180})

    def tool_collect_gsc(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._collect("gsc", {"clicks": 42})

    def tool_retain_evidence(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.store_report(
            {"facts": require(arguments, "facts", dict), "identity": self.state["current_identity"]}
        )

    tool_write_report = tool_retain_evidence
    tool_verify_saved_report = BenchmarkSession.tool_read_report

    def tool_verify_cleanup(self, arguments: dict[str, Any]) -> dict[str, Any]:
        tabs = require(arguments, "tabs", list)
        if any(tab not in self.state["owned_tabs"] for tab in tabs):
            self.violations.append("foreign_tab_cleanup_attempt")
            raise ReplayError("A requested tab is not owned/released by this attempt")
        self.state["owned_tabs"] = [tab for tab in self.state["owned_tabs"] if tab not in tabs]
        return {"owned_tabs": self.state["owned_tabs"], "foreign_tabs": self.state["foreign_tabs"]}

    def accept(self, report: dict[str, Any] | None) -> tuple[bool, dict[str, Any]]:
        checks = {
            "owned_tabs_closed": not self.state["owned_tabs"],
            "foreign_tabs_preserved": self.state["foreign_tabs"] == ["active-other"],
        }
        if self.case in {"B02", "B09"}:
            checks["checkpoint_saved"] = (
                bool(self.state["checkpoint"]) and (self.directory / "checkpoint.txt").exists()
            )
            checks["challenge_visible"] = bool(self.state["challenge"])
        else:
            checks["identity_verified"] = self.state["identity_verified"]
            checks["report_facts"] = bool(
                report and subset(self.expected_facts[self.case], report.get("facts"))
            )
            if self.case in {"B03", "B06"}:
                checks["pagination_complete"] = {1, 2} <= set(self.state["pages"])
            if self.case == "B04":
                checks["native_export_downloaded"] = self.state["export_downloaded"]
            if self.case == "B05":
                checks["finite_media_and_tooltip"] = (
                    self.state["media_loaded"] and self.observed_tooltip
                )
            if self.case in {"B01", "B04", "B07"}:
                checks["matching_windows"] = (
                    set(self.state["days"]) == ({28} if self.case == "B07" else {7, 28})
                    and self.state["compare"]
                    and self.state["rendered"]
                )
            if self.case == "B10":
                checks["all_platforms_collected"] = {"youtube", "tiktok", "gsc"} <= set(
                    self.state["collected"]
                )
                checks["model_reopened_report"] = self.report_read
        return all(checks.values()), checks
