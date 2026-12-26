"""An adapter is never built from a configuration that holds a masked secret
(ADR-0021 phase 0 item 1).

The registry APIs return connections with their secrets masked. If such a
document ever reached the worker (an inline environment copied from a masked
read, a reader left on the wrong route), the mask would be sent to the target
as if it were the password. The adapter registry refuses first, and says why.
"""

import pytest

from payprobe_common.crypto import mask_value
from worker.adapters.registry import AdapterRegistry


def test_a_masked_secret_in_an_adapter_config_is_refused():
    registry = AdapterRegistry(
        {
            "adapters": {
                "acq": {
                    "adapter": "http",
                    "base_url": "http://acq.test",
                    "auth": {"password": mask_value("s3cret")},
                }
            }
        }
    )
    with pytest.raises(ValueError) as exc:
        registry._config_for("acq")
    message = str(exc.value)
    assert "acq" in message and "auth.password" in message and "masked" in message


def test_the_agent_spelling_of_a_mask_is_refused_too():
    registry = AdapterRegistry(
        {
            "adapters": {
                "acq": {
                    "adapter": "http",
                    "base_url": "http://acq.test",
                    "api_key": "<secret:deadbeef>",
                }
            }
        }
    )
    with pytest.raises(ValueError):
        registry._config_for("acq")


def test_a_mask_inherited_through_extends_or_defaults_is_refused():
    registry = AdapterRegistry(
        {
            "adapter_defaults": {"http": {"api_key": mask_value("k")}},
            "adapters": {"acq": {"adapter": "http", "base_url": "http://acq.test"}},
        }
    )
    with pytest.raises(ValueError):
        registry._config_for("acq")


def test_an_ordinary_config_and_a_reference_pass():
    registry = AdapterRegistry(
        {
            "adapters": {
                "acq": {
                    "adapter": "http",
                    "base_url": "http://acq.test",
                    "api_key": "real-value",
                    "client_secret": "${secret.acq}",
                }
            }
        }
    )
    assert registry._config_for("acq")["api_key"] == "real-value"
