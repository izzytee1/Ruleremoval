BEGIN;
-- Active membership now determines normal feature access. No CASCADE:
-- fail closed if an unexpected dependency still requires either table.
DROP TABLE public.role_permissions;
DROP TABLE public.permissions;
COMMIT;
