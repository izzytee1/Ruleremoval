-- Extend existing permissions without replacing historical grants or RLS.
begin;
insert into public.permissions(id,key,description) values
 ('ba13e87d-bdb7-45d4-95fd-54b61a21e99d','calls.make','Make and answer calls'),
 ('b07f66bd-e95f-4b6a-acb1-3be1ac79d663','sms.send','Send SMS'),
 ('4051543c-dfc3-457c-a2ae-7031bd21564b','whatsapp.send','Use WhatsApp'),
 ('28dc940e-4efa-48af-9351-8a3deae5df9e','email.connect','Connect mailboxes')
on conflict (key) do nothing;
insert into public.role_permissions(role_id,permission_id)
select r.id,p.id from public.roles r cross join public.permissions p
where p.key in ('calls.make','sms.send','whatsapp.send','email.connect')
and (r.system_name='owner' or (r.system_name='rep' and exists (
 select 1 from public.role_permissions rp join public.permissions existing on existing.id=rp.permission_id
 where rp.role_id=r.id and (
   (p.key in ('calls.make','sms.send','whatsapp.send') and existing.key in ('leads.write','campaigns.manage'))
   or (p.key='email.connect' and existing.key in ('email.read','email.send'))
 )
)))
on conflict do nothing;
commit;
