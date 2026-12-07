"""MCP tools for the training calendar, readiness, and nutrition."""

import sys

if sys.version_info >= (3, 15):
    from typing import runtime_checkable

    from key_value.aio.protocols import AsyncKeyValue

    # FastMCP 3.4 pins py-key-value-aio <0.5. In 0.4.6 this subprotocol
    # inherits runtime checks. Python 3.15 requires it to declare them itself.
    runtime_checkable(AsyncKeyValue)
