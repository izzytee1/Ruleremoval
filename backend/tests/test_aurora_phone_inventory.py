import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from forge_backend.services import aurora_phone_inventory as inventory


class PhoneInventoryTests(unittest.IsolatedAsyncioTestCase):
    def test_dedup_by_identity_not_display_name(self):
        rows = inventory.normalize([
            {"id": "AA-BB-CC-00-00-01", "name": "same Name", "connected": False},
            {"id": "aa:bb:cc:00:00:01", "name": "same Name", "connected": True},
            {"id": "aa:bb:cc:00:00:02", "name": "same Name", "connected": False},
        ])
        self.assertEqual(len(rows), 2)
        self.assertEqual([row["windows_connected"] for row in rows], [True, False])
        self.assertTrue(all(row["id"].startswith("windows-paired:") and row["discovery_only"] for row in rows))

    async def test_refreshes_without_browser_and_fails_closed(self):
        first = [{"id": "windows-paired:one", "name": "Fixture", "windows_connected": True, "discovery_only": True}]
        results = [first, OSError("offline")]
        states = []
        calls = []

        async def sleep(seconds):
            calls.append(seconds)
            states.append(inventory.snapshot())
            if len(states) == 2:
                raise asyncio.CancelledError

        with patch.object(inventory, "enabled", return_value=True), patch.object(
            inventory.asyncio, "to_thread", new=AsyncMock(side_effect=results)
        ), patch.object(inventory.time, "monotonic", return_value=100), patch.object(inventory.asyncio, "sleep", side_effect=sleep):
            with self.assertRaises(asyncio.CancelledError):
                await inventory.run_inventory()
        self.assertEqual(calls, [15, 15])
        self.assertEqual(states[0]["devices"], first)
        self.assertEqual(states[1], {"status": "unavailable", "refresh_seconds": 15, "devices": []})

    def test_disabled_or_stale_never_exposes_inventory(self):
        with patch.object(inventory, "_state", "ready"), patch.object(inventory, "_snapshot", [{"id": "fixture"}]), patch.object(inventory, "sampled_at", 1):
            with patch.object(inventory, "enabled", return_value=False):
                self.assertEqual(inventory.snapshot()["devices"], [])
            with patch.object(inventory, "enabled", return_value=True), patch.object(inventory.time, "monotonic", return_value=50):
                self.assertEqual(inventory.snapshot()["status"], "unavailable")
                self.assertEqual(inventory.snapshot()["devices"], [])
