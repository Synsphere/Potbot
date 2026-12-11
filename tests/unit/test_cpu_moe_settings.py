import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.sandbox_llama_runtime import LlamaSandboxSettings


@pytest.mark.parametrize(
    "settings",
    [
        {"cpu_moe": True, "cpu_moe_layers": 24},
        {"cpu_moe_layers": -1},
        {"cpu_moe_layers": True},
        {"cpu_moe_layers": "24"},
        {"load_mode": "uncontrolled"},
    ],
)
def test_ambiguous_or_unbounded_cpu_offload_configuration_is_rejected(settings):
    with pytest.raises(InvalidInputError):
        LlamaSandboxSettings(**settings)
