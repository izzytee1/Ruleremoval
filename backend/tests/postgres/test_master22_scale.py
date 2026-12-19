"""Large dataset qualification on the migrated, disposable PostgreSQL database.

Measures actual list_leads queries and serialization under forced tenant RLS.
Does not certify concurrent load, provider latency or browser rendering of 150k rows.
"""
import asyncio
import os
from time import perf_counter
from types import SimpleNamespace

import asyncpg
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from forge_backend.api.router import list_leads
from forge_backend.core.database import set_request_context
from forge_backend.models import Lead
from test_auth_rls import identities, postgres  # noqa: F401


def test_150000_leads_pagination_search_and_owner_isolation(postgres, identities):
    ids, _ = identities
    count = 150_000

    async def scenario():
        admin_url = os.environ["IPHONELINK_TEST_POSTGRES_URL"]
        role_name = postgres[0].split("://", 1)[1].split(":", 1)[0]
        admin = await asyncpg.connect(admin_url)
        try:
            await admin.execute(f"GRANT SELECT ON public.leads, public.lead_contact_identities, public.lead_documents TO {role_name}")
        finally:
            await admin.close()
        writer = create_async_engine(admin_url.replace("postgresql://", "postgresql+asyncpg://", 1), poolclass=NullPool)
        reader = create_async_engine(postgres[0].replace("postgresql://", "postgresql+asyncpg://", 1), poolclass=NullPool)
        try:
            async with AsyncSession(writer, expire_on_commit=False) as db:
                await set_request_context(db, organization_id=ids["org-a"])
                for start in range(0, count, 1000):
                    await db.execute(insert(Lead), [
                        {"external_id": f"scale-{i:06d}", "company_name": f"Scale Merchant {i:06d}",
                         "contact_name": "Synthetic Contact", "owner_user_id": ids["rep-a"] if i % 2 == 0 else ids["owner"],
                         "sheet_name": "Scale qualification"}
                        for i in range(start, min(start + 1000, count))
                    ])
                await db.commit()
            async with AsyncSession(reader, expire_on_commit=False) as db:
                await set_request_context(db, organization_id=ids["org-a"])
                owner = SimpleNamespace(id=ids["owner"], role="owner", _forge_organization_id=ids["org-a"])
                rep = SimpleNamespace(id=ids["rep-a"], role="rep", _forge_organization_id=ids["org-a"])
                async def read(user, **options):
                    started = perf_counter()
                    page = await list_leads(user=user, db=db, limit=100, offset=options.pop("offset", 0), **options)
                    seconds = perf_counter() - started
                    assert seconds < 10, f"Lead page exceeded 10-second qualification ceiling: {seconds:.2f}s"
                    print(f"Scale query {user.role}: {seconds:.3f}s; total={page['total']}; offset={page['offset']}")
                    return page
                first = await read(owner, sheet="Scale qualification")
                assert first["total"] == count and len(first["leads"]) == 100 and first["next_offset"] == 100
                last = await read(owner, sheet="Scale qualification", offset=count - 100)
                assert len(last["leads"]) == 100 and last["next_offset"] is None
                assert first["leads"][0]["external_id"] != last["leads"][0]["external_id"]
                match = await read(owner, q="scale-149999")
                assert match["total"] == 1 and match["leads"][0]["external_id"] == "scale-149999"
                # Retained Rule 8: reps never browse Ben's full lead sheet; owner rows (half) are excluded.
                assigned = await read(rep, sheet="Scale qualification")
                assert assigned["total"] == count // 2
                # Enable privacy in the tenant, then verify only owner rows disappear.
                from sqlalchemy import update
                from forge_backend.models import Organization
                async with AsyncSession(writer) as private:
                    await private.execute(update(Organization).where(Organization.id == ids["org-a"]).values(owner_leads_private=True))
                    await private.commit()
                assigned = await read(rep, sheet="Scale qualification")
                assert assigned["total"] == count // 2
                assert all(int(row["external_id"].split("-")[-1]) % 2 == 0 for row in assigned["leads"])
            async with AsyncSession(reader, expire_on_commit=False) as db:
                await set_request_context(db, organization_id=ids["org-b"])
                other = await list_leads(user=SimpleNamespace(id=ids["rep-b"], role="rep", _forge_organization_id=ids["org-b"]), db=db,
                                         sheet="Scale qualification", limit=100, offset=0)
                assert other["total"] == 0 and other["leads"] == []
        finally:
            # Remove only our synthetic data, not other qualification fixtures.
            async with AsyncSession(writer) as db:
                from sqlalchemy import text
                await set_request_context(db, organization_id=ids["org-a"])
                await db.execute(text("DELETE FROM public.leads WHERE organization_id = :org AND sheet_name = :sheet AND external_id LIKE 'scale-%'"),
                                 {"org": ids["org-a"], "sheet": "Scale qualification"})
                await db.commit()
            await writer.dispose()
            await reader.dispose()

    asyncio.run(scenario())
