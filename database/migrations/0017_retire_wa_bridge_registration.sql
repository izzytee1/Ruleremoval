-- Live WhatsApp relays now use the signed CRM session of the engine's own user.
-- Preserve historical registration rows while making old credentials unusable.
UPDATE public.bridge_keys
SET revoked_at = now()
WHERE kind = 'wa' AND revoked_at IS NULL;
