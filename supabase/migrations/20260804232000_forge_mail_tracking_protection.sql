-- Forward-only incoming email tracking protection metadata.
alter table public.mail_messages
    add column if not exists tracking_pixels_blocked integer not null default 0
    check (tracking_pixels_blocked >= 0);
