"""Mailbox sync lock registry must not retain idle mailbox IDs."""
import asyncio
import gc

from forge_backend.services import inbound_sync


def setup_function():
    inbound_sync._MAILBOX_SYNC_LOCKS.clear()
    inbound_sync._MAILBOX_SYNC_USERS.clear()


def test_idle_mailbox_locks_are_released_after_churn():
    async def churn():
        for index in range(250):
            mailbox_id = f"mailbox-{index}"
            lock = inbound_sync._mailbox_sync_lock(mailbox_id)
            async with lock:
                assert inbound_sync._MAILBOX_SYNC_LOCKS[mailbox_id] is lock
            inbound_sync._release_mailbox_sync_lock(mailbox_id, lock)
        gc.collect()
        assert inbound_sync._MAILBOX_SYNC_LOCKS == {}
        assert inbound_sync._MAILBOX_SYNC_USERS == {}

    asyncio.run(churn())


def test_lock_is_shared_while_waiters_exist_and_released_afterwards():
    async def scenario():
        mailbox_id = "shared-mailbox"
        first = inbound_sync._mailbox_sync_lock(mailbox_id)
        started = asyncio.Event()
        release_first = asyncio.Event()
        seen = []

        async def holder():
            async with first:
                started.set()
                await release_first.wait()
                seen.append("holder")
            inbound_sync._release_mailbox_sync_lock(mailbox_id, first)

        async def waiter():
            await started.wait()
            second = inbound_sync._mailbox_sync_lock(mailbox_id)
            assert second is first
            async with second:
                seen.append("waiter")
            inbound_sync._release_mailbox_sync_lock(mailbox_id, second)

        holder_task = asyncio.create_task(holder())
        waiter_task = asyncio.create_task(waiter())
        await started.wait()
        await asyncio.sleep(0)
        assert mailbox_id in inbound_sync._MAILBOX_SYNC_LOCKS
        release_first.set()
        await asyncio.gather(holder_task, waiter_task)
        assert seen == ["holder", "waiter"]
        assert mailbox_id not in inbound_sync._MAILBOX_SYNC_LOCKS

    asyncio.run(scenario())


def test_concurrent_mailboxes_do_not_block_each_other():
    async def scenario():
        order = []

        async def work(mailbox_id, delay):
            lock = inbound_sync._mailbox_sync_lock(mailbox_id)
            async with lock:
                order.append(f"{mailbox_id}-start")
                await asyncio.sleep(delay)
                order.append(f"{mailbox_id}-end")
            inbound_sync._release_mailbox_sync_lock(mailbox_id, lock)

        await asyncio.gather(work("a", 0.05), work("b", 0.01))
        assert order.index("b-end") < order.index("a-end")
        assert inbound_sync._MAILBOX_SYNC_LOCKS == {}

    asyncio.run(scenario())
