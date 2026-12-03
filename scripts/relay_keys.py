"""Print fresh Relay API keys / agent token for a .env file."""

from __future__ import annotations

import secrets

print(f"RELAY_API_KEYS=relay_{secrets.token_urlsafe(24)}")
print(f"RELAY_AGENT_TOKEN=agent_{secrets.token_urlsafe(32)}")
