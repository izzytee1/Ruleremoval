"""Independent historical upgrade, transaction and restricted-role probes."""
import asyncio, importlib.util, json, os
from pathlib import Path
import asyncpg
ROOT=Path(__file__).resolve().parents[1]
BASE='postgresql://postgres@127.0.0.1:55432/'
spec=importlib.util.spec_from_file_location('bootstrap',ROOT/'tools/bootstrap-test-postgres.py')
bootstrap=importlib.util.module_from_spec(spec);spec.loader.exec_module(bootstrap)
async def main():
 admin=await asyncpg.connect(BASE+'forge_test')
 await admin.execute('CREATE DATABASE qualification_upgrade2_test')
 c=await asyncpg.connect(BASE+'qualification_upgrade2_test')
 await c.execute('CREATE SCHEMA storage; CREATE TABLE storage.buckets(id text PRIMARY KEY,name text UNIQUE,public boolean DEFAULT false,file_size_limit bigint,allowed_mime_types text[]); CREATE TABLE storage.objects(id uuid PRIMARY KEY DEFAULT gen_random_uuid(),bucket_id text REFERENCES storage.buckets(id),name text,UNIQUE(bucket_id,name)); ALTER TABLE storage.buckets ENABLE ROW LEVEL SECURITY; ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;')
 paths=sorted((ROOT/'supabase/migrations').glob('*.sql'))
 checkpoint='20261216040000'
 for p in paths:
  if p.stem.startswith(checkpoint):
   # Retain synthetic records across the privacy settings transition.
   await c.execute("INSERT INTO organizations(id,name,slug,share_owner_leads) VALUES ('qual-shared','Synthetic shared','qual-shared',true),('qual-private','Synthetic private','qual-private',false)")
  async with c.transaction(): await c.execute(bootstrap.migration_body(p))
 rows=[dict(r) for r in await c.fetch("SELECT id,owner_leads_private FROM organizations WHERE id LIKE 'qual-%' ORDER BY id")]
 assert rows==[{'id':'qual-private','owner_leads_private':True},{'id':'qual-shared','owner_leads_private':False}],rows
 print('Historical upgrade preserves explicit privacy:',rows)
 before=await c.fetchval('SELECT count(*) FROM organizations')
 tx=c.transaction();await tx.start()
 await c.execute("INSERT INTO organizations(id,name,slug) VALUES ('qual-rollback','Synthetic rollback','qual-rollback')")
 await tx.rollback()
 assert await c.fetchval('SELECT count(*) FROM organizations')==before
 print('Rollback preserves previous state')
 await c.close();await admin.execute('DROP DATABASE qualification_upgrade2_test');await admin.close()
 r=await asyncpg.connect('postgresql://aurora_runtime@127.0.0.1:55432/forge_consolidated_test')
 row=dict(await r.fetchrow("select rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,rolreplication from pg_roles where rolname=current_user"));assert not any(row.values())
 assert await r.fetchval("select count(*) from pg_class c join pg_namespace n on c.relnamespace=n.oid where n.nspname='public' and c.relkind='r' and (not c.relrowsecurity or not c.relforcerowsecurity)")==0
 for sql in ['CREATE TABLE public.qualification_forbidden(id int)', 'DELETE FROM public.outbound_reservations']:
  try: await r.execute(sql)
  except asyncpg.InsufficientPrivilegeError: print('Correctly denied:',sql)
  else: raise AssertionError('Runtime privilege unexpectedly granted: '+sql)
 print('Restricted role flags and forced RLS verified',row)
 await r.close()
asyncio.run(main())
