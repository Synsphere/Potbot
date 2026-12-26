"""Native credential storage and first-use PostgreSQL connection resolution.

Only OS credential backends are selected. No file, null or plugin fallback is
accepted, and database URLs are never returned by the management CLI. Explicit
environment values remain useful for CI/headless hosts and are never autosaved.
"""

from __future__ import annotations

import argparse
import getpass
import hmac
import importlib
import json
import os
import re
import sys
import warnings
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, Protocol, TextIO, cast
from urllib.parse import parse_qs, unquote, urlsplit

from potbot.domain.errors import (
    CapabilityUnavailableError,
    DomainError,
    InvalidInputError,
    SourceUnavailableError,
)

Purpose = Literal["application", "admin"]
SERVICE_NAME = "DanceFlow.Potbot"
PROFILE_ENV = "POTBOT_CREDENTIAL_PROFILE"
_PROFILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
SERVICE_CREDENTIAL_NAMES = (
    "providers.anthropic",
    "providers.openai",
    "providers.xai",
    "providers.gemini",
    "providers.evolink",
    "research.brave",
    "research.tavily",
    "research.openalex",
    "research.semantic_scholar",
    "api.access_token",
    "api.setup_token",
    "ui.password",
    "ui.cookie_secret",
    "ui.password_confirmed",
)
_NAMES = {"postgres.application", "postgres.admin", *SERVICE_CREDENTIAL_NAMES}


def _is_provider_credential(name: str) -> bool:
    from flowproviders import get_provider
    from flowproviders.configuration import configuration_schema

    from potbot.models.compatible_services import is_compatible_provider

    if not name.startswith("providers."):
        return False
    provider = name.removeprefix("providers.")
    if is_compatible_provider(provider):
        return True
    try:
        spec = get_provider(provider)
        return spec.id == provider and any(field.secret for field in configuration_schema(provider))
    except InvalidInputError:
        return False


def _is_provider_options(name: str) -> bool:
    from potbot.provider_routes import option_account

    if not name.startswith("provider_options."):
        return False
    try:
        return option_account(name.removeprefix("provider_options.")) == name
    except InvalidInputError:
        return False


def service_credential_names() -> tuple[str, ...]:
    """Include installed configurable routes without treating web logins as API keys."""
    from flowproviders import list_providers
    from flowproviders.configuration import configuration_schema

    return tuple(
        sorted(
            {
                *SERVICE_CREDENTIAL_NAMES,
                *(
                    "providers." + spec.id
                    for spec in list_providers()
                    if any(field.secret for field in configuration_schema(spec.id))
                ),
            }
        )
    )


def _validate_service_credential(name: str) -> None:
    if name not in SERVICE_CREDENTIAL_NAMES and not _is_provider_credential(name):
        raise InvalidInputError("Unknown service credential name.")


_BROWSER_LOGIN_NAME = re.compile(r"browser_login\.[a-f0-9]{64}\Z")
_MCP_TOKEN_NAME = re.compile(r"mcp\.oauth\.[a-f0-9]{64}\Z")
_REMOTE_SSH_NAME = re.compile(
    r"remote_nodes\.[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.ssh\Z"
)
_PURPOSE_ENV = {"application": "POTBOT_DSN", "admin": "POTBOT_ADMIN_DSN"}
_URL_ERROR = "Enter a PostgreSQL URL for one explicit host and database; its value is not logged."
_CONNECTION_ERROR = (
    "Could not verify the PostgreSQL connection. Check the address, credentials, TLS "
    "settings and server availability, then retry. No URL or password was logged."
)
_STORE_ERROR = (
    "The OS credential store is unavailable or locked. Unlock the native credential vault "
    "(Windows Credential Manager, macOS Keychain, or Linux Secret Service), or provide "
    "POTBOT_DSN/POTBOT_ADMIN_DSN explicitly for a headless run. No plaintext fallback is used."
)


class KeyringBackend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


class ParentKeystoreBackend:
    """Managed-WSL adapter that bypasses D-Bus/Secret Service readiness races."""

    priority = 1

    def get_password(self, service: str, username: str) -> str | None:
        from potbot.syn_release.parent_keystore_client import ParentKeystoreError, secret_get

        try:
            return secret_get(service, username)
        except ParentKeystoreError:
            raise CapabilityUnavailableError(
                "The Windows parent keystore is unavailable or denied the credential read."
            ) from None

    def set_password(self, service: str, username: str, password: str) -> None:
        from potbot.syn_release.parent_keystore_client import ParentKeystoreError, secret_set

        try:
            secret_set(service, username, password)
        except ParentKeystoreError:
            raise CapabilityUnavailableError(
                "The Windows parent keystore is unavailable or denied the credential write."
            ) from None

    def delete_password(self, service: str, username: str) -> None:
        from potbot.syn_release.parent_keystore_client import ParentKeystoreError, secret_delete

        try:
            secret_delete(service, username)
        except ParentKeystoreError:
            raise CapabilityUnavailableError(
                "The Windows parent keystore is unavailable or denied the credential deletion."
            ) from None


def native_backend(platform_name: str | None = None) -> KeyringBackend:
    """Select a bundled native adapter without loading configurable plugin chains."""
    platform_name = sys.platform if platform_name is None else platform_name
    if platform_name == "linux" and os.environ.get("POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED") == "1":
        required = (
            "POTBOT_PARENT_KEYSTORE_HOST",
            "POTBOT_PARENT_KEYSTORE_PORT",
            "POTBOT_PARENT_KEYSTORE_SESSION",
            "POTBOT_PARENT_KEYSTORE_TOKEN",
        )
        if any(not os.environ.get(name) for name in required):
            raise CapabilityUnavailableError(
                "Windows-managed WSL requires the authenticated parent-keystore RPC."
            )
        return ParentKeystoreBackend()
    choices = {
        "win32": ("keyring.backends.Windows", "WinVaultKeyring"),
        "darwin": ("keyring.backends.macOS", "Keyring"),
        "linux": ("keyring.backends.SecretService", "Keyring"),
    }
    selected = choices.get(platform_name)
    if selected is None:
        raise CapabilityUnavailableError(_STORE_ERROR)
    try:
        module = importlib.import_module(selected[0])
        backend = getattr(module, selected[1])()
        if backend.priority <= 0:
            raise RuntimeError("Native backend is disabled")
        return cast(KeyringBackend, backend)
    except Exception:
        # Backend errors can contain service names, decrypted values or paths.
        raise CapabilityUnavailableError(_STORE_ERROR) from None


def credential_profile(environment: Mapping[str, str] | None = None) -> str:
    environment = os.environ if environment is None else environment
    profile = environment.get(PROFILE_ENV, "default")
    if not isinstance(profile, str) or not _PROFILE.fullmatch(profile):
        raise InvalidInputError(
            "Credential profile must be a bounded letters/digits/dot/dash name."
        )
    return profile


class CredentialStore:
    """Profile-scoped values held only by the operating system's credential vault.

    Backend injection supports deterministic contract tests; application startup
    always uses the explicit native selector above.
    """

    def __init__(self, profile: str = "default", *, backend: KeyringBackend | None = None) -> None:
        self.profile = credential_profile({PROFILE_ENV: profile})
        self._provided_backend = backend

    def _backend(self) -> KeyringBackend:
        if self._provided_backend is None:
            self._provided_backend = native_backend()
        return self._provided_backend

    def _account(self, name: str) -> str:
        if (
            name not in _NAMES
            and not _MCP_TOKEN_NAME.fullmatch(name)
            and not _BROWSER_LOGIN_NAME.fullmatch(name)
            and not _REMOTE_SSH_NAME.fullmatch(name)
            and not _is_provider_credential(name)
            and not _is_provider_options(name)
        ):
            raise InvalidInputError("Unknown credential name.")
        return f"{self.profile}:{name}"

    def get(self, name: str) -> str | None:
        account = self._account(name)
        try:
            value = self._backend().get_password(SERVICE_NAME, account)
        except CapabilityUnavailableError:
            raise
        except Exception:
            raise CapabilityUnavailableError(_STORE_ERROR) from None
        if value is not None and (not isinstance(value, str) or not value or "\x00" in value):
            raise CapabilityUnavailableError(
                "The stored credential is invalid; replace it explicitly."
            )
        return value

    def set(self, name: str, value: str) -> None:
        account = self._account(name)
        if not isinstance(value, str) or not value or len(value) > 4096 or "\x00" in value:
            raise InvalidInputError("Credential value is empty or outside the supported bound.")
        self._check_provider_options(name, value)
        try:
            backend = self._backend()
            backend.set_password(SERVICE_NAME, account, value)
            persisted = backend.get_password(SERVICE_NAME, account)
            if not isinstance(persisted, str) or not hmac.compare_digest(
                value.encode(), persisted.encode()
            ):
                raise RuntimeError("Credential persistence was not confirmed")
        except CapabilityUnavailableError:
            raise
        except Exception:
            raise CapabilityUnavailableError(
                "Credential persistence was not confirmed by the OS vault. Startup did not save "
                "a plaintext copy; unlock or repair the vault and retry."
            ) from None

    def delete(self, name: str) -> bool:
        account = self._account(name)
        if self.get(name) is None:
            return False
        self._check_provider_options(name)
        try:
            backend = self._backend()
            backend.delete_password(SERVICE_NAME, account)
            if backend.get_password(SERVICE_NAME, account) is not None:
                raise RuntimeError("Credential removal was not confirmed")
        except CapabilityUnavailableError:
            raise
        except Exception:
            raise CapabilityUnavailableError(
                "Credential removal was not confirmed by the OS vault."
            ) from None
        return True

    def _check_provider_options(self, name: str, replacement: str | None = None) -> None:
        """CLI rotation/removal must not make a hidden credential public later."""
        if not name.startswith("providers."):
            return
        provider = name.removeprefix("providers.")
        if not _is_provider_options("provider_options." + provider):
            return
        from potbot.provider_routes import load_options, validate_public_secrecy

        try:
            options = load_options(provider, self)
            previous = self.get(name)
            secrets = tuple(value for value in (previous, replacement) if value is not None)
            validate_public_secrecy(options, secrets)
        except InvalidInputError:
            raise InvalidInputError(
                "Repair public provider configuration before changing its credential."
            ) from None

    def status(self) -> dict[str, object]:
        return {
            "profile": self.profile,
            "storage": "native_os_credential_vault",
            "application_configured": self.get("postgres.application") is not None,
            "admin_configured": self.get("postgres.admin") is not None,
        }


def validate_postgres_url(value: str) -> str:
    """Bound new persisted inputs to one explicit endpoint; never include them in errors."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 4096
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise InvalidInputError(_URL_ERROR)
    try:
        parsed = urlsplit(value)
        query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
        if (
            parsed.scheme not in {"postgres", "postgresql"}
            or not parsed.hostname
            or "," in unquote(parsed.hostname)
            or not parsed.path.startswith("/")
            or len(parsed.path) <= 1
            or "/" in parsed.path[1:]
            or parsed.fragment
            or any(len(values) != 1 for values in query.values())
            or any("," in query.get(name, [""])[0] for name in ("host", "hostaddr", "port"))
        ):
            raise ValueError
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError
    except (ValueError, TypeError):
        raise InvalidInputError(_URL_ERROR) from None
    return value


def connection_failure_reason(error: Exception) -> str:
    """Classify trusted driver diagnostics without returning their private text."""
    state = getattr(error, "sqlstate", None)
    if state in {"28P01", "28000"}:
        return "authentication_or_access_rejected"
    if state == "3D000":
        return "database_not_found"
    # libpq connection failures often have no SQLSTATE. Match only known
    # diagnostic fragments and emit a fixed label, never the matched text.
    diagnostic = str(error).lower()
    categories = (
        (
            "host_resolution_failed",
            (
                "could not translate host name",
                "name or service not known",
                "getaddrinfo failed",
                "failed to resolve host",
            ),
        ),
        (
            "authentication_or_access_rejected",
            (
                "password authentication failed",
                "no password supplied",
                "no pg_hba.conf entry",
                "authentication failed",
            ),
        ),
        (
            "tls_connection_failed",
            (
                "certificate verify failed",
                "ssl error",
                "tls error",
                "server does not support ssl",
                "ssl is required",
                "root certificate file",
                "certificate validation failed",
            ),
        ),
        ("connection_refused", ("connection refused", "actively refused")),
        (
            "connection_timed_out",
            (
                "connection timeout",
                "connection timed out",
                "timeout expired",
            ),
        ),
    )
    if re.search(r'\bdatabase "[^"\r\n]+" does not exist\b', diagnostic):
        return "database_not_found"
    for reason, fragments in categories:
        if any(fragment in diagnostic for fragment in fragments):
            return reason
    return "unclassified_connection_failure"


def validate_connection(dsn: str) -> None:
    """Check connectivity read-only, with bounded connect and statement timeouts.

    A connection check does not migrate, provision roles, or grant authorization.
    Prompted/stored URLs have one endpoint so libpq does not multiply the connect
    timeout over an arbitrary host list.
    """
    try:
        import psycopg

        with psycopg.connect(
            dsn,
            connect_timeout=5,
            application_name="potbot-startup-check",
            options="-c default_transaction_read_only=on -c statement_timeout=3000 -c lock_timeout=3000",
        ) as connection:
            if connection.execute("SELECT 1").fetchone() != (1,):
                raise RuntimeError("Unexpected database response")
    except ImportError:
        raise CapabilityUnavailableError(
            "PostgreSQL support is missing; run the uv startup launcher."
        ) from None
    except Exception as error:
        reason = connection_failure_reason(error)
        raise SourceUnavailableError(f"{_CONNECTION_ERROR} Diagnostic: {reason}.") from None


def _interactive_allowed(interactive: bool | None, environment: Mapping[str, str]) -> bool:
    if interactive is not None:
        return interactive
    if environment.get("POTBOT_NON_INTERACTIVE", "").lower() in {"1", "true", "yes"}:
        return False
    return sys.stdin.isatty() and sys.stderr.isatty()


def _hidden_prompt(label: str) -> str:
    try:
        with warnings.catch_warnings():
            # getpass otherwise falls back to echoed input on an unsuitable TTY.
            warnings.simplefilter("error", getpass.GetPassWarning)
            return getpass.getpass(label)
    except (getpass.GetPassWarning, EOFError, OSError):
        raise InvalidInputError(
            "A hidden credential prompt requires an interactive terminal."
        ) from None
    except KeyboardInterrupt:
        raise InvalidInputError("Credential entry was cancelled.") from None


def prompt_and_store(
    store: CredentialStore,
    purpose: Purpose = "application",
    *,
    interactive: bool | None = None,
    environment: Mapping[str, str] | None = None,
    prompt: Callable[[str], str] | None = None,
    validator: Callable[[str], None] | None = None,
    output: TextIO | None = None,
) -> str:
    environment = os.environ if environment is None else environment
    if purpose not in _PURPOSE_ENV:
        raise InvalidInputError("Unknown PostgreSQL credential purpose.")
    if not _interactive_allowed(interactive, environment):
        raise InvalidInputError(
            f"PostgreSQL credentials are missing. Set {_PURPOSE_ENV[purpose]} for this run, "
            "or run startup/credentials set in an interactive terminal."
        )
    # Confirm the vault can be opened before asking the user to enter a secret.
    store.get(f"postgres.{purpose}")
    stream = sys.stderr if output is None else output
    print(
        f"Configure the PostgreSQL {purpose} connection for profile {store.profile}.", file=stream
    )
    print(
        "Enter its connection URL. Input is hidden and will be saved in the OS credential vault.",
        file=stream,
    )
    value = validate_postgres_url((prompt or _hidden_prompt)(f"PostgreSQL {purpose} URL: "))
    if validator is None:
        validate_connection(value)
    else:
        try:
            validator(value)
        except Exception:
            # Even custom checks must not place a driver's raw diagnostic or URL
            # in the command's structured error output.
            raise SourceUnavailableError(_CONNECTION_ERROR) from None
    store.set(f"postgres.{purpose}", value)
    print("PostgreSQL connection verified and saved in the OS credential vault.", file=stream)
    return value


def resolve_postgres_dsn(
    purpose: Purpose = "application",
    *,
    environment: Mapping[str, str] | None = None,
    store: CredentialStore | None = None,
    interactive: bool | None = None,
    prompt: Callable[[str], str] | None = None,
    validator: Callable[[str], None] | None = None,
    output: TextIO | None = None,
) -> str:
    """Explicit environment, then native vault, then a verified hidden prompt."""
    environment = os.environ if environment is None else environment
    if purpose not in _PURPOSE_ENV:
        raise InvalidInputError("Unknown PostgreSQL credential purpose.")
    explicit = environment.get(_PURPOSE_ENV[purpose])
    if explicit:
        # Preserve existing libpq keyword DSNs and caller-controlled connection
        # parameters; environment values are an explicit, nonpersistent override.
        return explicit
    store = store or CredentialStore(credential_profile(environment))
    try:
        existing = store.get(f"postgres.{purpose}")
    except CapabilityUnavailableError:
        if not _interactive_allowed(interactive, environment):
            raise InvalidInputError(
                f"PostgreSQL credentials are unavailable in this headless session. Set "
                f"{_PURPOSE_ENV[purpose]}, or unlock a native credential vault."
            ) from None
        raise
    if existing is not None:
        return validate_postgres_url(existing)
    return prompt_and_store(
        store,
        purpose,
        interactive=interactive,
        environment=environment,
        prompt=prompt,
        validator=validator,
        output=output,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot credentials", description=__doc__)
    parser.add_argument("--profile", default=None)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show whether native credentials exist, never their values")
    commands.add_parser("service-status", help="inspect hosted API credential presence")
    commands.add_parser("api-show", help="display the API token to an interactive terminal only")
    commands.add_parser(
        "setup-show", help="display the distinct setup token to an interactive terminal only"
    )
    for name in ("service-set", "service-delete"):
        command = commands.add_parser(name)
        command.add_argument("--name", required=True)
    for name in ("browser-login-status", "browser-login-set", "browser-login-delete"):
        command = commands.add_parser(
            name, help="manage one explicit website account in the native vault"
        )
        command.add_argument("--workspace", required=True)
        command.add_argument("--principal", required=True)
        command.add_argument("--origin", required=True)
        command.add_argument("--account", required=True)
    for name in ("set", "delete"):
        command = commands.add_parser(name)
        command.add_argument("--purpose", choices=tuple(_PURPOSE_ENV), default="application")
    args = parser.parse_args(argv)
    try:
        store = CredentialStore(args.profile if args.profile is not None else credential_profile())
        result: dict[str, Any]
        if args.command == "status":
            result = store.status()
        elif args.command == "service-status":
            result = {
                "profile": store.profile,
                "configured": {
                    name: store.get(name) is not None for name in service_credential_names()
                },
            }
        elif args.command in {"api-show", "setup-show"}:
            if not sys.stdout.isatty() or not sys.stdin.isatty():
                raise InvalidInputError("Token display requires an interactive terminal.")
            name = "api.setup_token" if args.command == "setup-show" else "api.access_token"
            token = store.get(name)
            if token is None:
                raise CapabilityUnavailableError("No requested token is configured.")
            print(
                ("Potbot setup key: " if args.command == "setup-show" else "Potbot API key: ")
                + token,
                flush=True,
            )
            return 0
        elif args.command in {"browser-login-status", "browser-login-set", "browser-login-delete"}:
            from uuid import UUID

            from potbot.controller.browser_login import login_vault_slot
            from potbot.domain.auth import WorkspaceContext

            try:
                actor = WorkspaceContext(UUID(args.workspace), UUID(args.principal))
                slot = login_vault_slot(actor, args.origin, UUID(args.account))
            except (ValueError, TypeError):
                raise InvalidInputError(
                    "Use explicit workspace, principal and account UUIDs."
                ) from None
            if args.command == "browser-login-set":
                value = _hidden_prompt("Website account credential (hidden; native vault only): ")
                confirm = _hidden_prompt("Confirm website account credential (hidden): ")
                if not hmac.compare_digest(value.encode(), confirm.encode()):
                    raise InvalidInputError("Credential confirmation does not match.")
                store.set(slot, value)
                result = {"saved": True}
            elif args.command == "browser-login-delete":
                result = {"deleted": store.delete(slot)}
            else:
                result = {"configured": store.get(slot) is not None}
        elif args.command == "service-set":
            _validate_service_credential(args.name)
            value = _hidden_prompt(f"Value for {args.name} (hidden): ")
            if any(not 33 <= ord(char) <= 126 for char in value):
                raise InvalidInputError(
                    "API credentials must contain only visible ASCII characters."
                )
            if args.name in {"api.access_token", "api.setup_token"} and len(value) < 32:
                raise InvalidInputError("API access and setup tokens need at least 32 characters.")
            store.set(args.name, value)
            result = {"profile": store.profile, "name": args.name, "saved": True}
        elif args.command == "service-delete":
            _validate_service_credential(args.name)
            result = {
                "profile": store.profile,
                "name": args.name,
                "deleted": store.delete(args.name),
            }
        elif args.command == "set":
            prompt_and_store(store, args.purpose)
            result = {"profile": store.profile, "purpose": args.purpose, "saved": True}
        else:
            result = {
                "profile": store.profile,
                "purpose": args.purpose,
                "deleted": store.delete(f"postgres.{args.purpose}"),
            }
        print(json.dumps({"schema_version": 1, "data": result}, sort_keys=True))
        return 0
    except DomainError as error:
        print(
            json.dumps({"schema_version": 1, "error": error.to_dict()}, sort_keys=True),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
