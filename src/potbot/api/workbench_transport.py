"""Slow storage policy for Home workbench requests. Only reads may be repeated."""

from __future__ import annotations

from potbot.desktop_settings_client import (
    MAX_RESPONSE,
    NativeSettingsError,
    Transport,
    http_transport,
)


def workbench_request(
    transport: Transport,
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    *,
    response_limit: int = MAX_RESPONSE,
    mutation_timeout: int = 60,
) -> tuple[int, bytes]:
    if transport is not http_transport:
        return transport(method, url, headers, body)
    read = method == "GET" and body is None

    def send(timeout: int) -> tuple[int, bytes]:
        return http_transport(
            method, url, headers, body, response_limit=response_limit, timeout=timeout
        )

    if not read:
        return send(mutation_timeout)
    try:
        response = send(20)
        if response[0] not in {502, 503, 504}:
            return response
    except NativeSettingsError as error:
        if error.code != "unavailable":
            raise
    return send(40)
