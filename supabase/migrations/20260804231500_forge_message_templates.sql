-- Forward-only authoritative Email and SMS templates.
-- id / created_by_user_id are varchar(36), matching entities.py's
-- MessageTemplate (String(36), app-supplied) and every other table's id,
-- not a native uuid: a uuid FK against users.id (varchar(36)) cannot even
-- be created.
create table if not exists public.message_templates (
    id varchar(36) primary key,
    channel text not null check (channel in ('email','sms')),
    name text not null,
    subject text not null default '',
    body text not null,
    ai_default boolean not null default false,
    published boolean not null default false,
    archived boolean not null default false,
    version integer not null default 1 check (version > 0),
    created_by_user_id varchar(36) not null references public.users(id),
    updated_at timestamptz not null default now(),
    unique (channel, name)
);
create index if not exists ix_message_templates_channel_state on public.message_templates(channel, published, archived);
alter table public.message_templates enable row level security;
alter table public.message_templates force row level security;
