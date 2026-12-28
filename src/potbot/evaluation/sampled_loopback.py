"""Explicit sampling for the existing plain-text loopback transport only."""

from __future__ import annotations

import math
from typing import Any


class SamplingClient:
    """Inject requested parameters at the existing transport's HTTP boundary.

    No retry, URL substitution, remote service, or changes to other suites.
    Reject schema/other transports that already set generation parameters.
    """

    def __init__(self, client: Any, temperature: float, seed: int):
        if (
            type(temperature) not in (int, float)
            or not math.isfinite(temperature)
            or not 0 < temperature <= 2
            or type(seed) is not int
            or not 0 <= seed <= 2**31 - 1
        ):
            raise ValueError("Invalid requested sampling settings")
        self.client = client
        self.settings = {"temperature": temperature, "seed": seed}

    def stream(self, method, url, **kwargs):
        data = kwargs.get("json")
        if (
            method != "POST"
            or not isinstance(data, dict)
            or not url.endswith("/chat/completions")
            or any(k in data for k in ("temperature", "seed", "response_format"))
        ):
            raise ValueError("Sampling requires the ordinary loopback text request")
        kwargs["json"] = {**data, **self.settings}
        return self.client.stream(method, url, **kwargs)


def request_sampled(transport, target, prompt, temperature: float, seed: int):
    from potbot.evaluation.agentic_model_transport import BenchmarkTransport

    if target.backend != "loopback_openai":
        raise ValueError("Explicit sampling is only implemented for loopback OpenAI")

    # Reuse the checked identity, loopback URL, response size and no-retry
    # handling. The HTTP proxy only adds parameters to its ordinary request.
    def invoke(client):
        isolated = BenchmarkTransport(
            local_key=transport.local_key, http_client=SamplingClient(client, temperature, seed)
        )
        return isolated.request(target, prompt)

    if transport.http_client is not None:
        return invoke(transport.http_client)
    import httpx

    with httpx.Client(
        timeout=httpx.Timeout(90.0, connect=5.0),
        follow_redirects=False,
        trust_env=False,
        limits=httpx.Limits(max_connections=1),
    ) as client:
        return invoke(client)
