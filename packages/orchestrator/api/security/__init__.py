"""The security test module (ADR-0021), off by default.

``PAYPROBE_SECURITY_MODULE=1`` turns it on. The setting is read on every call,
so a test or an operator changes it without a second code path at import time.
With the module off every ``/security/*`` route answers 404 and the portal
shows no Security group.
"""

from __future__ import annotations

import os

_ON = ("1", "true", "yes", "on")


def module_enabled() -> bool:
    return os.environ.get("PAYPROBE_SECURITY_MODULE", "").strip().lower() in _ON
