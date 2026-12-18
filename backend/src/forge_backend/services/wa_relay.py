"""WhatsApp relay specializes the authenticated device transport."""

from __future__ import annotations

import logging
from typing import Any


from forge_backend.services.phone_relay import PhoneRelayManager

log = logging.getLogger(__name__)


class WaRelayManager(PhoneRelayManager):
    label = "WhatsApp bridge"

    async def handle_event(self, message: dict[str, Any]) -> None:
        # Inbound WhatsApp messages are pulled by inbound_sync through
        # /messages; the only unsolicited frames are keepalive pings.
        log.info("%s received unsolicited event kind=%s", self.label, message.get("event"))
        return
