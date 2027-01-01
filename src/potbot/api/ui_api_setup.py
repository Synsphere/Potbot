"""Operator-only, value-blind management of hosted API credentials.

Keys remain in the *existing native OS vault* under the service's credential
profile. This service is deliberately not an agent-facing Cog, configuration
file, workspace RLS secret table, or a general key/value storage endpoint.

Both the ordinary workspace bearer and a separate operator setup capability
must be supplied to every request. The latter is stored as ``api.setup_token``
in the native vault and is sent only by the server-side Next.js bridge.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from flowproviders import UniversalProviderClient
from starlette.concurrency import run_in_threadpool

from potbot.domain.errors import (
    CapabilityUnavailableError,
    InvalidInputError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.models.compatible_services import CompatibleService
from potbot.models.providers import PROVIDERS, HostedProviderClient, ProviderAPIError
from potbot.provider_routes import ProviderRoutes, option_account, validate_public_secrecy
from potbot.service_credentials import ServiceCredentials

if TYPE_CHECKING:
    from potbot.domain.auth import WorkspaceContext
    from potbot.persistence.database import Database

_SETUP_ACCOUNT = "api.setup_token"
_MAX_KEY_BYTES = 4096
_HEADERS = {
    "Cache-Control": "private, no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'",
}


def _valid_key(value: object) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= _MAX_KEY_BYTES
        or any(not 33 <= ord(char) <= 126 for char in value)
    ):
        raise InvalidInputError("API key must be a bounded visible ASCII token")
    return value


def _valid_setup_token(value: object) -> bool:
    return (
        isinstance(value, str)
        and 32 <= len(value) <= 4096
        and all(33 <= ord(char) <= 126 for char in value)
    )


def _test_models(credentials: ServiceCredentials, provider: str) -> int:
    """Metadata GET only, with exact catalog destinations and persisted options."""
    if provider in PROVIDERS:
        client = HostedProviderClient(credentials.resolve)
        try:
            return len(client.list_models(provider))
        finally:
            client.close()
    with UniversalProviderClient(
        credentials.resolve_route_secret, options={provider: credentials.provider_options(provider)}
    ) as universal:
        return len(universal.list_models(provider))


class ApiSetupCredentials:
    """Value-blind native-vault CRUD and explicit metadata connectivity tests.

    The profile is operator-global, NOT per-workspace. Database workspace
    authentication is performed by the route before any action against the
    vault. A distinct setup token is mandatory for all operations.
    """

    def __init__(
        self,
        credentials: ServiceCredentials,
        *,
        changed: Callable[[str], None] | None = None,
        probe: Callable[[ServiceCredentials, str], int] = _test_models,
        compatible_services: tuple[CompatibleService, ...] = (),
    ) -> None:
        self.credentials = credentials
        self.changed = changed
        self.probe = probe
        self.routes = ProviderRoutes(compatible_services)
        self.services = self.routes.ids
        self._hosted = {*PROVIDERS, *(entry.id for entry in compatible_services)}
        self._mutation_lock = threading.RLock()
        self._test_lock = threading.Lock()

    def authorize_setup(self, presented: str | None) -> None:
        # Do not use the workspace's general API bearer as a vault mutation
        # capability. No secret is returned to a client, even on failure.
        if not _valid_setup_token(presented):
            raise ScopeDeniedError("Operator setup permission required")
        expected = self.credentials.store.get(_SETUP_ACCOUNT)
        if not _valid_setup_token(expected):
            raise CapabilityUnavailableError("Operator setup is not provisioned")
        assert isinstance(presented, str) and isinstance(expected, str)
        if not hmac.compare_digest(presented, expected):
            raise ScopeDeniedError("Operator setup permission required")

    def _state(self, provider: str) -> dict[str, Any]:
        name = self.provider(provider)
        metadata = self.routes.metadata(name)
        fields = self.routes.fields(name)
        secret = next((field for field in fields if field.secret), None)
        if not fields:
            access = metadata["access"]
            status = (
                "retired"
                if access == "retired"
                else ("unavailable" if access in {"unavailable", "unverified"} else "external")
            )
            return {
                **metadata,
                "configured": False,
                "status": status,
                "source": None,
                "editable": False,
                "credentialConfigured": False,
                "credentialEditable": False,
                "configurationEditable": False,
                "configuration": {},
            }
        variable = metadata["environmentVariable"]
        override = self.credentials.environment.get(variable) if variable else None
        source = None
        credential_value = None
        credential_editable = secret is not None
        if override is not None and override != "":
            credential_value = override
            status = "configured" if _valid_key_safe(override) else "invalid_environment"
            source = "environment"
            credential_editable = False
        else:
            try:
                stored = self.credentials.store.get("providers." + name) if secret else None
                credential_value = stored
                status = (
                    "configured"
                    if stored is not None and _valid_key_safe(stored)
                    else "invalid_vault"
                    if stored is not None
                    else "missing"
                )
                if stored is not None:
                    source = "native_vault"
            except CapabilityUnavailableError:
                status = "vault_unavailable"
                credential_editable = False
        credential_configured = status == "configured"
        public_fields = tuple(field for field in fields if not field.secret)
        configuration_editable = bool(public_fields) and name not in self.routes.compatible
        try:
            options = self.routes.options(name, self.credentials.store)
            validate_public_secrecy(options, (credential_value,) if credential_value else ())
        except InvalidInputError:
            options = {}
            status = "invalid_configuration"
        except CapabilityUnavailableError:
            options = {}
            status = "vault_unavailable"
            configuration_editable = False
        options_complete = all(
            not field.required or options.get(field.name) for field in public_fields
        )
        credential_complete = credential_configured or secret is None or not secret.required
        valid = status not in {
            "invalid_environment",
            "invalid_vault",
            "vault_unavailable",
            "invalid_configuration",
        }
        configured = bool(valid and options_complete and credential_complete)
        if configured:
            status = "configured" if credential_configured else "ready"
        elif valid and credential_complete and not options_complete:
            status = "configuration_required"
        return {
            **metadata,
            "configured": configured,
            "status": status,
            "source": source,
            "editable": credential_editable or configuration_editable,
            "credentialConfigured": credential_configured,
            "credentialEditable": credential_editable,
            "configurationEditable": configuration_editable,
            "configuration": options,
        }

    def provider(self, value: str) -> str:
        return self.routes.provider(value)

    def _changed(self, provider: str) -> None:
        # Only the admitted text directory owns a hosted model cache. Universal
        # routes are not silently promoted to text providers by saving a key.
        if self.changed is not None and provider in self._hosted:
            self.changed(provider)

    def catalog(self) -> dict[str, Any]:
        return {
            "schema": "potbot-api-setup/v1",
            "scope": "operator_credential_profile",
            "profile": self.credentials.store.profile,
            "storage": "native_os_credential_vault",
            "secretsExposed": False,
            "providers": [self._state(provider) for provider in self.services],
        }

    def put(self, provider: str, key: object, *, confirm: bool, replace: bool) -> dict[str, Any]:
        """Backward-compatible credential-only request from older clients."""
        return self.configure(provider, {"api_key": key}, confirm=confirm, replace=replace)

    def configure(
        self, provider: str, values: object, *, confirm: bool, replace: bool
    ) -> dict[str, Any]:
        name = self.provider(provider)
        if confirm is not True or type(replace) is not bool:
            raise InvalidInputError("Explicit API credential confirmation required")
        fields = {field.name: field for field in self.routes.fields(name)}
        if not fields or not isinstance(values, dict) or not values or set(values) - fields.keys():
            raise InvalidInputError("Use the provider's declared configuration fields.")
        secret_value = _valid_key(values["api_key"]) if "api_key" in values else None
        with self._mutation_lock:
            state = self._state(name)
            if not state["editable"]:
                raise StateMismatchError("Environment override or vault prevents editing")
            if secret_value is not None:
                if not state["credentialEditable"]:
                    raise StateMismatchError(
                        "Environment override or vault prevents credential editing"
                    )
                if state["source"] == "native_vault" and not replace:
                    raise StateMismatchError("Credential exists; explicitly approve rotation")
            public = {key: value for key, value in values.items() if not fields[key].secret}
            options = self.routes.validated_options(name, {**state["configuration"], **public})
            secrets = [secret_value] if secret_value is not None else []
            if state["credentialConfigured"]:
                secrets.append(self.credentials.resolve(f"secret://providers/{name}"))
            validate_public_secrecy(options, tuple(secrets))
            if public and name not in self.routes.compatible and not state["configurationEditable"]:
                raise StateMismatchError("Provider public configuration is not editable")
            # Validate required values and destinations before either vault write.
            if public and name not in self.routes.compatible:
                self.credentials.store.set(
                    option_account(name), json.dumps(options, separators=(",", ":"))
                )
            if secret_value is not None:
                self.credentials.store.set("providers." + name, secret_value)
                self._changed(name)
            confirmed = self._state(name)
            # The OS vault writes each slot with readback. Reconcile the full
            # intended state too; a stale/missing final projection cannot
            # acknowledge a saved configuration. Public-only repair remains
            # valid even when no required token is configured yet.
            if public and confirmed["configuration"] != options:
                raise CapabilityUnavailableError("Provider configuration persistence was not confirmed")
            if secret_value is not None:
                persisted = self.credentials.store.get("providers." + name)
                if (
                    not confirmed["credentialConfigured"]
                    or confirmed["source"] != "native_vault"
                    or not isinstance(persisted, str)
                    or not hmac.compare_digest(secret_value, persisted)
                ):
                    raise CapabilityUnavailableError("Provider credential persistence was not confirmed")
            return confirmed

    def delete(self, provider: str, *, confirm: bool) -> dict[str, Any]:
        name = self.provider(provider)
        if confirm is not True:
            raise InvalidInputError("Explicit API credential deletion confirmation required")
        with self._mutation_lock:
            state = self._state(name)
            if not state["credentialEditable"]:
                raise StateMismatchError("Environment override or vault prevents editing")
            if state["status"] == "invalid_configuration":
                raise StateMismatchError(
                    "Repair public configuration before removing the credential"
                )
            deleted = self.credentials.store.delete("providers." + name)
            if deleted:
                self._changed(name)
            return {**self._state(name), "deleted": deleted}

    def test(
        self, provider: str, discover: Callable[[], dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        name = self.provider(provider)
        state = self._state(name)
        if not state["modelDiscoverySupported"]:
            return {"id": name, "verified": False, "status": "unsupported"}
        if not state["configured"]:
            return {"id": name, "verified": False, "status": "not_configured"}
        # Only one outbound probe per service process at a time. Deployment
        # rate limiting must also be enforced at the reverse proxy/edge.
        if not self._test_lock.acquire(blocking=False):
            raise StateMismatchError("A provider connectivity test is already running")
        try:
            try:
                result = discover() if discover and name in self._hosted else None
                if result is not None:
                    models = len(result["models"])
                elif name in self.routes.compatible and self.probe is _test_models:
                    client = HostedProviderClient(
                        self.credentials.resolve,
                        compatible_service=self.routes.compatible.__getitem__,
                    )
                    try:
                        models = len(client.list_models(name))
                    finally:
                        client.close()
                else:
                    models = self.probe(self.credentials, name)
                if type(models) is not int or not 0 <= models <= 10000:
                    raise ValueError("Invalid metadata probe count")
            except ProviderAPIError as error:
                # Emit a small category; never reflect a remote error body,
                # HTTP headers, raw URL, key or exception text.
                status = (
                    "authentication_rejected"
                    if error.status_code in {401, 403}
                    else "rate_limited"
                    if error.status_code == 429
                    else "provider_unavailable"
                )
                return {"id": name, "verified": False, "status": status}
            except (CapabilityUnavailableError, InvalidInputError):
                return {"id": name, "verified": False, "status": "provider_unavailable"}
            except Exception:
                return {"id": name, "verified": False, "status": "provider_unavailable"}
            outcome = {"id": name, "verified": True, "status": "reachable", "modelCount": models}
            if result is not None:
                outcome["catalogUpdated"] = result["cached"] is True
            return outcome
        finally:
            self._test_lock.release()


def _valid_key_safe(value: object) -> bool:
    try:
        _valid_key(value)
        return True
    except InvalidInputError:
        return False


async def _document(request: Request, *, max_bytes: int = 12288) -> dict[str, Any]:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise InvalidInputError("Expected application/json")
    try:
        declared = int(request.headers.get("content-length") or "0")
    except ValueError:
        raise InvalidInputError("Invalid API setup content length") from None
    if declared < 0 or declared > max_bytes:
        raise InvalidInputError("API setup request is too large")
    chunks = bytearray()
    try:
        async with asyncio.timeout(5):
            async for part in request.stream():
                chunks.extend(part)
                if len(chunks) > max_bytes:
                    raise InvalidInputError("API setup request is too large")
    except (TimeoutError, UnicodeError):
        raise InvalidInputError("API setup request is invalid") from None

    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    try:
        value = json.loads(chunks.decode("utf-8"), object_pairs_hook=unique_pairs)
    except (ValueError, UnicodeError):
        raise InvalidInputError("Invalid API setup document") from None
    if not isinstance(value, dict):
        raise InvalidInputError("Expected API setup object")
    return value


def register_api_setup_routes(
    app: FastAPI,
    database: Database,
    authenticate: Callable[[str | None], WorkspaceContext],
    allowed_origins: tuple[str, ...],
    credentials: ServiceCredentials,
    *,
    changed: Callable[[str], None] | None = None,
    discover: Callable[[WorkspaceContext, str], dict[str, Any]] | None = None,
    compatible_services: tuple[CompatibleService, ...] = (),
) -> ApiSetupCredentials:
    """Register opt-in setup bridge; normal workspace API access is insufficient.

    This is intended for an operator Next.js bridge on the loopback service.
    The browser never receives the setup capability. The service's existing
    sanitized error middleware handles unexpected provider/vault failures.
    """
    service = ApiSetupCredentials(
        credentials, changed=changed, compatible_services=compatible_services
    )

    def actor(request: Request, *, mutating: bool) -> WorkspaceContext:
        if request.query_params:
            raise InvalidInputError("API setup does not accept query credentials")
        origin = request.headers.get("origin")
        if (
            (mutating and origin not in allowed_origins)
            or (origin is not None and origin not in allowed_origins)
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            raise ScopeDeniedError("Untrusted API setup origin")
        identity = authenticate(request.headers.get("authorization"))
        with database.transaction(identity):
            pass
        service.authorize_setup(request.headers.get("x-potbot-setup-token"))
        return identity

    def response(value: dict[str, Any]) -> JSONResponse:
        return JSONResponse(value, headers=_HEADERS)

    @app.post("/v1/ui/setup/browser-approval-proof")
    async def browser_approval_proof(request: Request) -> JSONResponse:
        from potbot.tools.browser_approval_proof import APPROVAL_KEY_ENV, sign_browser_approval

        if any(
            len(request.headers.getlist(name)) != 1
            for name in ("authorization", "origin", "x-potbot-setup-token", "content-type")
        ):
            raise ScopeDeniedError("Explicit operator approval required")
        identity = actor(request, mutating=True)
        body = await _document(request, max_bytes=1024)
        if set(body) != {"id", "decision", "revision", "confirm"} or body["confirm"] is not True:
            raise ScopeDeniedError("Explicit exact approval required")
        issued = int(time.time())
        proof = sign_browser_approval(
            os.environ.get(APPROVAL_KEY_ENV),
            identity.workspace_id,
            body["id"],
            body["revision"],
            body["decision"],
            issued,
        )
        return response(
            {"workspaceId": str(identity.workspace_id), "issued": issued, "proof": proof}
        )

    @app.post("/v1/ui/setup/native-owner-prepare-proof")
    async def native_owner_prepare_proof(request: Request) -> JSONResponse:
        from potbot.tools.browser_approval_proof import (
            APPROVAL_KEY_ENV,
            sign_native_owner_preparation,
        )

        if any(
            len(request.headers.getlist(name)) != 1
            for name in ("authorization", "origin", "x-potbot-setup-token", "content-type")
        ):
            raise ScopeDeniedError("Explicit native owner setup required")
        identity = actor(request, mutating=True)
        body = await _document(request, max_bytes=4096)
        issued = int(time.time())
        proof = sign_native_owner_preparation(
            os.environ.get(APPROVAL_KEY_ENV), identity, body, issued
        )
        return response(
            {"workspaceId": str(identity.workspace_id), "issued": issued, "proof": proof}
        )

    @app.post("/v1/ui/setup/native-owner-approval-proof")
    async def native_owner_approval_proof(request: Request) -> JSONResponse:
        from potbot.tools.browser_approval_proof import APPROVAL_KEY_ENV, sign_native_owner_approval

        if any(
            len(request.headers.getlist(name)) != 1
            for name in ("authorization", "origin", "x-potbot-setup-token", "content-type")
        ):
            raise ScopeDeniedError("Explicit operator approval required")
        identity = actor(request, mutating=True)
        body = await _document(request, max_bytes=1024)
        if (
            set(body) != {"id", "decision", "revision", "scopeSha256", "confirm"}
            or body["confirm"] is not True
        ):
            raise ScopeDeniedError("Explicit opaque host approval required")
        issued = int(time.time())
        proof = sign_native_owner_approval(
            os.environ.get(APPROVAL_KEY_ENV),
            identity,
            body["id"],
            body["revision"],
            body["scopeSha256"],
            body["decision"],
            issued,
        )
        return response(
            {"workspaceId": str(identity.workspace_id), "issued": issued, "proof": proof}
        )

    @app.post("/v1/ui/setup/native-owner-viewer-proof")
    async def native_owner_viewer_proof(request: Request) -> JSONResponse:
        from uuid import uuid4

        from potbot.tools.browser_approval_proof import APPROVAL_KEY_ENV, sign_native_owner_viewer

        if any(
            len(request.headers.getlist(name)) != 1
            for name in ("authorization", "origin", "x-potbot-setup-token", "content-type")
        ):
            raise ScopeDeniedError("Explicit native owner viewer authorization required")
        identity = actor(request, mutating=True)
        body = await _document(request, max_bytes=1024)
        if (
            set(body) != {"id", "revision", "scopeSha256", "confirm", "decision"}
            or body["confirm"] is not True
            or body["decision"] != "open-native-owner"
        ):
            raise ScopeDeniedError("Explicit exact native owner viewer required")
        issued, nonce = int(time.time()), uuid4().hex
        proof = sign_native_owner_viewer(
            os.environ.get(APPROVAL_KEY_ENV),
            identity,
            body["id"],
            body["revision"],
            body["scopeSha256"],
            nonce,
            issued,
        )
        return response(
            {
                "workspaceId": str(identity.workspace_id),
                "issued": issued,
                "nonce": nonce,
                "proof": proof,
            }
        )

    @app.post("/v1/ui/setup/private-signin-proof")
    async def private_signin_proof(request: Request) -> JSONResponse:
        from potbot.tools.browser_approval_proof import (
            APPROVAL_KEY_ENV,
            sign_private_signin_preparation,
        )

        if any(
            len(request.headers.getlist(name)) != 1
            for name in ("authorization", "origin", "x-potbot-setup-token", "content-type")
        ):
            raise ScopeDeniedError("Explicit operator setup required")
        identity = actor(request, mutating=True)
        body = await _document(request, max_bytes=4096)
        issued = int(time.time())
        proof = sign_private_signin_preparation(
            os.environ.get(APPROVAL_KEY_ENV), identity.workspace_id, body, issued
        )
        return response(
            {"workspaceId": str(identity.workspace_id), "issued": issued, "proof": proof}
        )

    @app.get("/v1/ui/setup/apis")
    async def list_apis(request: Request) -> JSONResponse:
        actor(request, mutating=False)
        return response(await run_in_threadpool(service.catalog))

    @app.put("/v1/ui/setup/apis/{provider}")
    async def save_api(request: Request, provider: str) -> JSONResponse:
        actor(request, mutating=True)
        name = service.provider(provider)
        body = await _document(request)
        if set(body) not in ({"key", "confirm", "replace"}, {"values", "confirm", "replace"}):
            raise InvalidInputError("Unexpected API credential fields")
        values = body["values"] if "values" in body else {"api_key": body["key"]}
        return response(
            await run_in_threadpool(
                service.configure, name, values, confirm=body["confirm"], replace=body["replace"]
            )
        )

    @app.delete("/v1/ui/setup/apis/{provider}")
    async def remove_api(request: Request, provider: str) -> JSONResponse:
        actor(request, mutating=True)
        name = service.provider(provider)
        body = await _document(request)
        if set(body) != {"confirm"}:
            raise InvalidInputError("Unexpected API credential fields")
        return response(await run_in_threadpool(service.delete, name, confirm=body["confirm"]))

    @app.post("/v1/ui/setup/apis/{provider}/test")
    async def test_api(request: Request, provider: str) -> JSONResponse:
        identity = actor(request, mutating=True)
        name = service.provider(provider)
        body = await _document(request)
        if set(body) != {"confirm"} or body["confirm"] is not True:
            raise InvalidInputError("Explicit metadata-only provider test confirmation required")
        refresh = (lambda: discover(identity, name)) if discover is not None else None
        return response(await run_in_threadpool(service.test, name, refresh))

    return service
