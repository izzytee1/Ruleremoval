-- Ensure account invitations use a pre-existing representative role.
-- Historical migration files remain unchanged.
INSERT INTO public.roles (id, organization_id, name, system_name)
SELECT gen_random_uuid()::text, o.id, 'Representative', 'rep'
FROM public.organizations o
WHERE NOT EXISTS (SELECT 1 FROM public.roles r
                  WHERE r.organization_id = o.id AND r.system_name = 'rep');
