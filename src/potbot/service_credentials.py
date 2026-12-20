"""Hosted API credentials resolved at use time, outside jobs and configuration."""

from __future__ import annotations

import os
from collections.abc import Mapping

from flowproviders.configuration import (
    PROVIDER_ENVIRONMENT as PROVIDER_ENVIRONMENT,
)
from flowproviders.configuration import (
    provider_credential_variable as provider_credential_variable,
)
from flowproviders.configuration import (
    resolve_provider_secret,
)

from potbot.credentials import CredentialStore, credential_profile
from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError


class ServiceCredentials:
    def __init__(
        self,
        *,
        environment: Mapping[str, str] | None = None,
        store: CredentialStore | None = None,
    ) -> None:
        self.environment = os.environ if environment is None else environment
        self.store = store or CredentialStore(credential_profile(self.environment))

    def resolve(self, reference: str) -> str:
        if not isinstance(reference, str):
            raise InvalidInputError("Unknown service credential reference.")
        if reference == "secret://api/access-token":
            name, variable = "api.access_token", "POTBOT_API_TOKEN"
        elif reference.startswith("secret://providers/"):
            return resolve_provider_secret(
                reference, store=self.store, environment=self.environment
            )
        else:
            raise InvalidInputError("Unknown service credential reference.")
        value = self.environment.get(variable)
        if not value:
            try:
                value = self.store.get(name)
            except CapabilityUnavailableError:
                raise CapabilityUnavailableError(
                    f"Unlock the native credential store or set {variable} explicitly."
                ) from None
        if (
            not isinstance(value, str)
            or not value
            or len(value) > 4096
            or any(not 33 <= ord(char) <= 126 for char in value)
            or (name == "api.access_token" and len(value) < 32)
        ):
            raise CapabilityUnavailableError(
                f"A valid {variable} or corresponding native credential is required."
            )
        return value

    def configured(self, provider: str) -> bool:
        try:
            self.resolve(f"secret://providers/{provider}")
            return True
        except CapabilityUnavailableError:
            return False

    def provider_options(self, provider: str) -> dict[str, str]:
        """Resolve validated public route options from the same native profile."""
        from potbot.provider_routes import load_options

        return load_options(provider, self.store)

    def resolve_route_secret(self, reference: str) -> str | None:
        """Universal routes may omit a credential only when their schema permits it."""
        from flowproviders import get_provider

        if not isinstance(reference, str) or not reference.startswith("secret://providers/"):
            raise InvalidInputError("Unknown provider route credential reference.")
        provider = reference.removeprefix("secret://providers/")
        spec = get_provider(provider)
        if spec.id != provider:
            raise InvalidInputError("Use the canonical provider route credential reference.")
        if (
            spec.auth_optional
            and not self.environment.get(provider_credential_variable(provider))
            and self.store.get("providers." + provider) is None
        ):
            return None
        # A locked vault or malformed supplied token remains an error. It must
        # not silently downgrade an authenticated connection to anonymous use.
        return self.resolve(reference)
