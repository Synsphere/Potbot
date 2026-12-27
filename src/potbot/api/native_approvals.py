"""Native operator review of exact browser and private sign-in approvals."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID, uuid4

from potbot.api.native_applications import ApplicationError, local_workspace, require
from potbot.api.workbench_transport import workbench_request
from potbot.desktop_settings_client import Transport, _json, http_transport
from potbot.desktop_state import WEB_UI_URL, XPRA_PORT
from potbot.domain.operation_workbench import canonical_uuid

_ID = r"[a-f0-9]{32}"
_UUID = r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"
_HOST = r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])"
_TOKEN = r"[A-Za-z0-9_-]{43}"


def matches(value: Any, pattern: str) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def integer(value: Any, high: int = 2**53 - 1) -> bool:
    return type(value) is int and 0 <= value <= high


@dataclass(frozen=True)
class Approval:
    id: str
    kind: str
    state: str
    revision: int
    scope: str
    session: str = ""
    expires: int | float = 0
    agent: str = ""
    account: str = ""
    task: str = ""
    paths: tuple[str, ...] = ()
    posts: int = 0
    read_after: bool = False
    old_commit: str | None = None
    new_commit: str = ""
    evidence: str = ""
    suite: str = ""
    tests: tuple[tuple[str, str, int], ...] = ()
    identity_provider: str | None = None
    native_hosts: tuple[str, ...] = ()
    scope_digest: str = ""


@dataclass(frozen=True)
class Inbox:
    workspace: str
    rows: tuple[Approval, ...]
    unavailable: tuple[str, ...]


@dataclass(frozen=True)
class PrivateTicket:
    workspace: str
    approval: Approval
    url: str = field(repr=False)
    input_token: str = field(repr=False)
    owner_control: bool = False


@dataclass(frozen=True)
class NativeOwnerTicket:
    workspace: str
    approval: Approval
    url: str = field(repr=False)
    owner_control: bool = True


def parse_native_owner(v: Any, workspace: str) -> Approval:
    from potbot.domain.errors import DomainError
    from potbot.tools.connect_policy import ConnectPolicy

    require(
        isinstance(v, dict)
        and set(v)
        == {
            "mode",
            "workspaceId",
            "sessionId",
            "accountId",
            "taskSha256",
            "primaryHost",
            "hosts",
            "tlsPort",
            "ownerOnly",
            "opaqueTls",
            "pathAndMethodRestrictions",
            "remember",
            "agentAccess",
            "expiresAt",
            "id",
            "scopeSha256",
            "revision",
            "state",
        }
    )
    require(
        v["mode"] == "owner-native-connect-v1"
        and v["workspaceId"] == workspace
        and matches(v["id"], _ID)
        and matches(v["sessionId"], _ID)
        and matches(v["accountId"], _UUID)
        and matches(v["taskSha256"], r"[a-f0-9]{64}")
        and matches(v["scopeSha256"], r"[a-f0-9]{64}")
        and integer(v["revision"])
        and type(v["expiresAt"]) in (int, float)
        and 0 <= v["expiresAt"] <= time.time() + 600
        and v["state"]
        in ("pending", "activating", "active", "declined", "revoked", "expired", "indeterminate")
        and type(v["hosts"]) is list
        and v["primaryHost"] in v["hosts"]
        and type(v["tlsPort"]) is int
        and v["tlsPort"] == 443
        and v["ownerOnly"] is True
        and v["opaqueTls"] is True
        and v["pathAndMethodRestrictions"] is False
        and v["remember"] is False
        and v["agentAccess"] is False
    )
    try:
        ConnectPolicy(tuple(v["hosts"]))
    except DomainError:
        raise ApplicationError("Invalid native owner host scope. Refresh the list.") from None
    return Approval(
        v["id"],
        "browser.native_owner",
        v["state"],
        v["revision"],
        v["primaryHost"],
        v["sessionId"],
        v["expiresAt"],
        account=v["accountId"],
        task=v["taskSha256"],
        native_hosts=tuple(v["hosts"]),
        scope_digest=v["scopeSha256"],
    )


def parse_private(value: Any) -> Approval:
    required = {
        "id",
        "kind",
        "state",
        "revision",
        "origin",
        "sessionId",
        "expiresAt",
        "agentId",
        "accountId",
        "taskSha256",
        "postPaths",
        "maxPosts",
        "readAfterSignIn",
    }
    require(isinstance(value, dict) and set(value) in (required, required | {"identityProvider"}))
    v = value
    paths = v["postPaths"]
    require(
        v["kind"] == "browser.private_signin"
        and matches(v["id"], _ID)
        and matches(v["sessionId"], _ID)
        and matches(v["origin"], "https://" + _HOST)
        and matches(v["agentId"], _UUID)
        and matches(v["accountId"], _UUID)
        and matches(v["taskSha256"], r"[a-f0-9]{64}")
        and integer(v["expiresAt"])
        and integer(v["revision"])
        and v["state"]
        in ("pending", "activating", "active", "declined", "revoked", "expired", "indeterminate")
        and isinstance(paths, list)
        and len(paths) <= 16
        and all(
            isinstance(p, str)
            and p.startswith("/")
            and not p.startswith("//")
            and not any(c in p for c in "? #%\\")
            and all(ord(c) > 32 for c in p)
            for p in paths
        )
        and integer(v["maxPosts"], 16)
        and type(v["readAfterSignIn"]) is bool
        and v.get("identityProvider") in (None, "google-v1", "distrokid-google-v1")
        and (
            v.get("identityProvider") != "distrokid-google-v1"
            or v["origin"] == "https://distrokid.com"
        )
    )
    return Approval(
        v["id"],
        v["kind"],
        v["state"],
        v["revision"],
        v["origin"],
        v["sessionId"],
        v["expiresAt"],
        v["agentId"],
        v["accountId"],
        v["taskSha256"],
        tuple(paths),
        v["maxPosts"],
        v["readAfterSignIn"],
        identity_provider=v.get("identityProvider"),
    )


def parse_browser(v: Any) -> Approval:
    require(
        isinstance(v, dict)
        and set(v)
        == {
            "id",
            "kind",
            "state",
            "revision",
            "host",
            "sessionId",
            "expiresAt",
            "approvedSessionId",
            "browserTtlSeconds",
        }
    )
    require(
        v["kind"] == "browser.readonly_https"
        and matches(v["id"], _ID)
        and matches(v["host"], _HOST)
        and "." in v["host"]
        and matches(v["sessionId"], _ID)
        and integer(v["revision"])
        and integer(v["expiresAt"])
        and v["browserTtlSeconds"] == 600
        and v["state"]
        in ("pending", "approved", "declined", "expired", "indeterminate", "launching")
        and (v["approvedSessionId"] is None or matches(v["approvedSessionId"], _ID))
    )
    return Approval(
        v["id"], v["kind"], v["state"], v["revision"], v["host"], v["sessionId"], v["expiresAt"]
    )


def parse_standing(v: Any) -> Approval:
    require(
        isinstance(v, dict)
        and set(v) == {"id", "host", "revision"}
        and matches(v["id"], _ID)
        and matches(v["host"], _HOST)
        and "." in v["host"]
        and type(v["revision"]) is int
        and v["revision"] == 0
    )
    return Approval(v["id"], "browser.standing", "remembered", v["revision"], v["host"])


def parse_tool(v: Any, workspace: str) -> Approval:
    require(isinstance(v, dict) and v.get("workspaceId") == workspace)
    require(
        matches(v.get("id"), _UUID)
        and matches(v.get("slug"), r"[a-z][a-z0-9-]{1,62}")
        and (v.get("oldCommit") is None or matches(v["oldCommit"], r"[a-f0-9]{40}"))
        and matches(v.get("newCommit"), r"[a-f0-9]{40}")
        and v["newCommit"] != v.get("oldCommit")
        and matches(v.get("evidenceSha256"), r"[a-f0-9]{64}")
        and matches(v.get("suiteSha256"), r"[a-f0-9]{64}")
        and v.get("state") in ("awaiting_approval", "approved", "rejected")
        and integer(v.get("revision"))
        and integer(v.get("passedTests"), 16)
        and 2 <= v["passedTests"]
    )
    tests = v.get("tests")
    require(
        isinstance(tests, list)
        and len(tests) == v["passedTests"]
        and all(
            isinstance(x, dict)
            and matches(x.get("name"), r"[a-z][a-z0-9_.-]{1,63}")
            and x.get("kind") in ("smoke", "unit", "integration", "regression")
            and integer(x.get("elapsedMs"), 180000)
            and x.get("passed") is True
            for x in tests
        )
    )
    return Approval(
        v["id"],
        "tool.activation",
        v["state"],
        v["revision"],
        v["slug"],
        old_commit=v.get("oldCommit"),
        new_commit=v["newCommit"],
        evidence=v["evidenceSha256"],
        suite=v["suiteSha256"],
        tests=tuple((x["name"], x["kind"], x["elapsedMs"]) for x in tests),
    )


@dataclass(frozen=True)
class NativeOwnerSetup:
    workspace: str
    principal: str
    session: str
    account: str
    task_digest: str
    primary_host: str
    hosts: tuple[str, ...]
    url: str = field(repr=False)

    def command(self) -> dict[str, Any]:
        return {
            "confirm": True,
            "workspaceId": self.workspace,
            "principalId": self.principal,
            "sessionId": self.session,
            "accountId": self.account,
            "taskSha256": self.task_digest,
            "primaryHost": self.primary_host,
            "hosts": list(self.hosts),
            "url": self.url,
        }


def local_principal() -> str:
    from potbot.service import ServiceConfig, config_path

    return ServiceConfig.load(config_path()).principal_id


class Approvals:
    def __init__(
        self,
        workspace: Callable[[], str] = local_workspace,
        transport: Transport = http_transport,
        principal: Callable[[], str] = local_principal,
    ) -> None:
        self.workspace, self.transport, self.principal = workspace, transport, principal

    def request(
        self,
        workspace: str,
        tail: str = "",
        body: dict[str, Any] | None = None,
        *,
        input_token: str | None = None,
        tool: bool = False,
    ) -> Any:
        require(str(canonical_uuid(workspace)) == workspace and self.workspace() == workspace)
        headers = {"X-Potbot-Workspace": workspace, "Accept": "application/json"}
        if body is not None:
            headers.update({"Origin": WEB_UI_URL, "Content-Type": "application/json"})
        if input_token is not None:
            require(matches(input_token, _TOKEN))
            headers["X-Potbot-Private-Input"] = input_token
        limit = 65536 if body is None else 16384 if "scopeSha256" in body else 4096
        status, raw = workbench_request(
            self.transport,
            "GET" if body is None else "POST",
            WEB_UI_URL + ("/api/ui/tools/upgrades" if tool else "/api/ui/approvals") + tail,
            headers,
            None if body is None else json.dumps(body).encode(),
            response_limit=limit,
            mutation_timeout=25 if input_token else 190,
        )
        require(status == 200 and self.workspace() == workspace)
        return _json(raw, response_limit=limit)

    def native_setup(
        self, *, url: str, hosts: tuple[str, ...], account: str, purpose: str
    ) -> NativeOwnerSetup:
        """Freeze the operator's explicit intent locally; no browser or network effect."""
        from urllib.parse import urlsplit

        from potbot.domain.auth import WorkspaceContext
        from potbot.domain.errors import DomainError
        from potbot.tools.browser_approval_proof import native_owner_preparation

        require(type(purpose) is str and bool(purpose.strip()) and len(purpose) <= 1024)
        require(type(url) is str and type(hosts) is tuple and type(account) is str)
        workspace, principal = self.workspace(), self.principal()
        try:
            actor = WorkspaceContext(UUID(workspace), UUID(principal))
            primary = urlsplit(url).netloc
            result = NativeOwnerSetup(
                workspace,
                principal,
                uuid4().hex,
                str(UUID(account)),
                hashlib.sha256(purpose.encode("utf8")).hexdigest(),
                primary,
                hosts,
                url,
            )
            native_owner_preparation(actor, result.command())
        except (ValueError, TypeError, UnicodeError, DomainError):
            raise ApplicationError(
                "Enter an exact HTTPS URL, account reference and required hosts."
            ) from None
        require(
            result.account == account
            and self.workspace() == workspace
            and self.principal() == principal
        )
        return result

    def prepare_native(self, setup: NativeOwnerSetup, *, confirmed: bool) -> Approval:
        """Create one pending request. Approval and viewer dispatch remain separate."""
        from potbot.domain.auth import WorkspaceContext
        from potbot.domain.errors import DomainError
        from potbot.tools.browser_approval_proof import native_owner_preparation

        require(
            confirmed is True
            and type(setup) is NativeOwnerSetup
            and self.workspace() == setup.workspace
            and self.principal() == setup.principal
        )
        command = setup.command()
        try:
            native_owner_preparation(
                WorkspaceContext(UUID(setup.workspace), UUID(setup.principal)), command
            )
        except (ValueError, TypeError, DomainError):
            raise ApplicationError("Native owner preparation scope invalid.") from None
        row = parse_native_owner(
            self.request(setup.workspace, "/prepare-native-owner", command), setup.workspace
        )
        require(
            self.principal() == setup.principal
            and row.state == "pending"
            and row.revision == 0
            and row.expires > time.time()
            and row.session == setup.session
            and row.account == setup.account
            and row.task == setup.task_digest
            and row.scope == setup.primary_host
            and row.native_hosts == setup.hosts
        )
        return row

    def inventory(self) -> Inbox:
        workspace = self.workspace()
        d = self.request(workspace)
        require(isinstance(d, dict) and d.get("workspaceId") == workspace)
        rows = []
        for key, parser, limit in (
            ("nativeOwnerSignIns", lambda v: parse_native_owner(v, workspace), 64),
            ("privateSignIns", parse_private, 64),
            ("browsers", parse_browser, 128),
            ("standing", parse_standing, 32),
            ("tools", lambda v: parse_tool(v, workspace), 64),
        ):
            values = d.get(key, [] if key == "nativeOwnerSignIns" else None)
            require(isinstance(values, list) and len(values) <= limit)
            rows.extend(parser(v) for v in values)
        unavailable = d.get("unavailable")
        require(
            isinstance(unavailable, list)
            and all(x in ("browser", "tools") for x in unavailable)
            and len({r.id for r in rows}) == len(rows)
        )
        return Inbox(workspace, tuple(rows), tuple(unavailable))

    def decide(self, observed: Inbox, row: Approval, decision: str, *, confirmed: bool) -> Approval:
        source = "tools" if row.kind == "tool.activation" else "browser"
        require(confirmed is True and row in observed.rows and source not in observed.unavailable)
        allowed = {
            "browser.native_owner": {
                "pending": {"approve-opaque-host-scope", "decline-native-owner"},
                "activating": {"revoke-native-owner"},
                "active": {"revoke-native-owner"},
            },
            "browser.private_signin": {
                "pending": {"signin_approve", "signin_decline"},
                "active": {"signin_revoke"},
            },
            "browser.readonly_https": {"pending": {"approve", "approve_always", "decline"}},
            "browser.standing": {"remembered": {"revoke"}},
            "tool.activation": {"awaiting_approval": {"tool_approve", "tool_reject"}},
        }
        require(
            decision in allowed.get(row.kind, {}).get(row.state, set())
            and (row.expires == 0 or row.expires > time.time())
        )
        current = self.inventory()
        require(
            current.workspace == observed.workspace
            and source not in current.unavailable
            and row in current.rows
        )
        if row.kind == "tool.activation":
            require(matches(row.id, _UUID))
            outcome = decision.removeprefix("tool_")
            data = self.request(
                current.workspace,
                "/" + row.id + "/" + outcome,
                {"revision": row.revision, "evidenceSha256": row.evidence},
                tool=True,
            )
            parsed = parse_tool(data, current.workspace)
            require(
                parsed
                == replace(
                    row,
                    state="approved" if outcome == "approve" else "rejected",
                    revision=row.revision + 1,
                )
            )
            return parsed
        if row.kind == "browser.native_owner":
            data = self.request(
                current.workspace,
                "/" + row.id,
                {
                    "decision": decision,
                    "revision": row.revision,
                    "scopeSha256": row.scope_digest,
                    "confirm": True,
                },
            )
            parsed = parse_native_owner(data, current.workspace)
            state = {
                "approve-opaque-host-scope": "active",
                "decline-native-owner": "declined",
                "revoke-native-owner": "revoked",
            }[decision]
            require(parsed == replace(row, state=state, revision=row.revision + 1))
            return parsed
        if row.kind == "browser.standing":
            data = self.request(
                current.workspace,
                "/" + row.id,
                {"decision": "revoke", "revision": row.revision, "confirm": True},
            )
            require(
                data
                == {
                    "id": row.id,
                    "host": row.scope,
                    "revision": row.revision + 1,
                    "state": "revoked",
                }
            )
            return replace(row, state="revoked", revision=row.revision + 1)
        data = self.request(
            current.workspace,
            "/" + row.id,
            {"decision": decision, "revision": row.revision, "confirm": True},
        )
        parsed = (parse_private if row.kind == "browser.private_signin" else parse_browser)(data)
        state = {
            "signin_approve": "active",
            "signin_decline": "declined",
            "signin_revoke": "revoked",
            "approve": "approved",
            "approve_always": "approved",
            "decline": "declined",
        }[decision]
        require(
            parsed.revision > row.revision
            and (row.kind != "browser.private_signin" or parsed.revision == row.revision + 1)
            and parsed == replace(row, state=state, revision=parsed.revision)
        )
        return parsed

    def open_native(self, workspace: str, row: Approval, *, confirmed: bool) -> NativeOwnerTicket:
        require(
            confirmed is True
            and row.kind == "browser.native_owner"
            and row.state == "active"
            and row.expires > time.time()
        )
        current = self.inventory()
        require(
            current.workspace == workspace
            and row in current.rows
            and "browser" not in current.unavailable
        )
        data = self.request(
            workspace,
            "/" + row.id,
            {
                "decision": "open-native-owner",
                "revision": row.revision,
                "scopeSha256": row.scope_digest,
                "confirm": True,
            },
        )
        endpoint = f"ws://127.0.0.1:{XPRA_PORT}/v1/xpra/native-owner/ws?ticket="
        require(
            type(data) is dict
            and set(data)
            == {
                "approvalId",
                "workspaceId",
                "revision",
                "scopeSha256",
                "wsUrl",
                "ownerControl",
            }
            and data["approvalId"] == row.id
            and data["workspaceId"] == workspace
            and data["revision"] == row.revision
            and data["scopeSha256"] == row.scope_digest
            and data["ownerControl"] is True
            and matches(data["wsUrl"], re.escape(endpoint) + _TOKEN)
        )
        return NativeOwnerTicket(workspace, row, data["wsUrl"])

    def open(self, workspace: str, row: Approval, *, confirmed: bool) -> PrivateTicket:
        require(
            confirmed is True
            and row.kind == "browser.private_signin"
            and row.state == "active"
            and row.expires > time.time()
        )
        # A second, separately scoped ticket follows only the explicit native
        # Approve and open / Open selection. Never replay either POST.
        current = self.inventory()
        require(
            current.workspace == workspace
            and row in current.rows
            and "browser" not in current.unavailable
        )
        d = self.request(
            workspace,
            "/" + row.id,
            {"decision": "signin_open", "revision": row.revision, "confirm": True},
        )
        require(
            isinstance(d, dict)
            and set(d)
            == {
                "approvalId",
                "workspaceId",
                "agentId",
                "sessionId",
                "origin",
                "revision",
                "wsUrl",
                "inputToken",
                "ownerControl",
            }
        )
        endpoint = f"ws://127.0.0.1:{XPRA_PORT}/v1/xpra/agent/ws?ticket="
        require(
            d["workspaceId"] == workspace
            and d["approvalId"] == row.id
            and d["agentId"] == row.agent
            and d["sessionId"] == row.session
            and d["origin"] == row.scope
            and d["revision"] == row.revision + 1
            and matches(d["wsUrl"], re.escape(endpoint) + _TOKEN)
            and matches(d["inputToken"], _TOKEN)
            and type(d["ownerControl"]) is bool
            and d["ownerControl"] is (row.posts > 0 or row.identity_provider is not None)
        )
        return PrivateTicket(
            workspace,
            replace(row, revision=d["revision"]),
            d["wsUrl"],
            d["inputToken"],
            d["ownerControl"],
        )

    def input(self, ticket: PrivateTicket, event: dict[str, Any]) -> None:
        require(
            ticket.approval.expires > time.time()
            and ticket.approval.posts > 0
            and not ticket.owner_control
        )
        # Only explicit owner button presses, never clipboard or model input.
        if set(event) == {"kind", "text"} and event["kind"] == "text":
            require(isinstance(event["text"], str) and 0 < len(event["text"]) <= 128)
        else:
            require(
                set(event) == {"kind", "key"}
                and event["kind"] == "key"
                and event["key"]
                in (
                    "Tab",
                    "Enter",
                    "Escape",
                    "Backspace",
                    "Delete",
                    "Home",
                    "End",
                    "ArrowLeft",
                    "ArrowRight",
                    "ArrowUp",
                    "ArrowDown",
                    "Space",
                )
            )
        if self.request(
            ticket.workspace, "/private-input", event, input_token=ticket.input_token
        ) != {"status": "sent"}:
            raise ApplicationError("Private input outcome uncertain. Do not replay.")
