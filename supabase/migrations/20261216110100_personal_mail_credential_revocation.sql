-- Revocation only. No SELECT of personal mailbox rows or returned credentials/content.
-- SECURITY INVOKER: the existing runtime SQL role remains subject to FORCE RLS.
CREATE OR REPLACE FUNCTION public.aurora_clear_personal_mail_credentials(target_user text, target_mailbox text)
RETURNS void LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
DECLARE
    actor_id text := nullif(current_setting('app.user_id', true), '');
    tenant_id text := nullif(current_setting('app.organization_id', true), '');
BEGIN
    IF actor_id IS NULL OR tenant_id IS NULL OR target_user IS NULL OR NOT EXISTS (
        SELECT 1 FROM public.organization_memberships m
        JOIN public.users u ON u.id = m.user_id
        JOIN public.organizations o ON o.id = m.organization_id
        WHERE m.user_id = actor_id AND m.organization_id = tenant_id AND m.active AND u.active AND o.active
    ) THEN
        RAISE EXCEPTION 'Account context required' USING ERRCODE = '42501';
    END IF;
    IF target_mailbox IS NULL OR actor_id <> target_user THEN
        IF target_mailbox IS NOT NULL OR NOT EXISTS (
            SELECT 1 FROM public.organization_memberships m
            JOIN public.roles r ON r.id = m.role_id AND r.organization_id = m.organization_id
            WHERE m.user_id = actor_id AND m.organization_id = tenant_id AND m.active AND r.system_name = 'owner'
        ) OR NOT EXISTS (
            SELECT 1 FROM public.organization_memberships m
            WHERE m.user_id = target_user AND m.organization_id = tenant_id AND NOT m.personal_email_allowed
        ) THEN
            RAISE EXCEPTION 'Personal mailbox revocation not authorized' USING ERRCODE = '42501';
        END IF;
    END IF;
    -- Scope only this write to the connector's existing restrictive mailbox policy.
    -- Tenant context never changes. The authenticated actor in the application never changes.
    -- On error the statement/subtransaction rolls back the local setting automatically.
    BEGIN
        PERFORM set_config('app.user_id', target_user, true);
        UPDATE public.mailboxes SET enabled = false, password_encrypted = '', login_username = '',
            imap_host = '', smtp_host = '', provider_label = '', last_sync_at = NULL,
            last_sync_error = NULL, sync_state = 'not_configured'
        WHERE organization_id = tenant_id AND owner_user_id = target_user
          AND NOT public.aurora_company_mailbox(email_address)
          AND (target_mailbox IS NULL OR id = target_mailbox);
        PERFORM set_config('app.user_id', actor_id, true);
    EXCEPTION WHEN OTHERS THEN
        PERFORM set_config('app.user_id', actor_id, true);
        RAISE;
    END;
END $$;
