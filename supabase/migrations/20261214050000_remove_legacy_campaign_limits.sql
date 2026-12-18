-- Retire artificial limits and repeat approvals without releasing held work.
update public.sms_campaigns set state = 'paused', audience_reviewed = false where state in ('running','scheduled','paused') and id in (select campaign_id from public.sms_campaign_recipients where status = 'needs_approval');
update public.sms_campaign_recipients set status = 'cancelled', failure_reason = 'Legacy approval retired; review and explicitly add to a new campaign if desired' where status = 'needs_approval';
alter table public.sms_campaign_recipients drop column blast_approved;
alter table public.sms_campaigns drop column allowed_weekdays, drop column window_start, drop column window_end, drop column daily_limit_per_rep, drop column campaign_limit, drop column daily_limit_per_phone;
alter table public.sms_campaigns alter column min_delay_seconds set default 0, alter column max_delay_seconds set default 0;
update public.email_campaigns set state = 'paused', audience_reviewed = false where state in ('running','scheduled','paused') and id in (select campaign_id from public.email_campaign_recipients where status = 'needs_approval');
update public.email_campaign_recipients set status = 'cancelled', failure_reason = 'Legacy approval retired; review and explicitly add to a new campaign if desired' where status = 'needs_approval';
alter table public.email_campaign_recipients drop column blast_approved;
alter table public.email_campaigns drop column allowed_weekdays, drop column window_start, drop column window_end, drop column daily_limit_per_rep, drop column campaign_limit;
alter table public.email_campaigns alter column min_delay_seconds set default 0, alter column max_delay_seconds set default 0;
alter table public.sending_policy drop column sms_daily_limit_per_device, drop column email_daily_limit_per_mailbox, drop column lead_cooldown_hours, drop column blast_repeat_hours, drop column sms_blast_approval_required, drop column email_blast_approval_required;
