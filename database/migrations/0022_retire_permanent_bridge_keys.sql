-- Legacy permanent bridge registrations are no longer consulted.
-- Historical migrations stay immutable; current relays use scoped CRM sessions.
DROP TABLE IF EXISTS public.bridge_keys;
