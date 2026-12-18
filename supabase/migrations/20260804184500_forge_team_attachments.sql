-- Forge CRM CRM persistent Team Chat attachments.
begin;

create table if not exists team_message_attachments (
    id varchar(36) primary key,
    message_id varchar(36) not null references team_messages(id) on delete cascade,
    uploaded_by_user_id varchar(36) not null references users(id),
    object_key varchar(900) not null unique,
    original_name varchar(500) not null,
    mime_type varchar(160) not null default 'application/octet-stream',
    size_bytes integer not null default 0,
    sha256 varchar(64) not null,
    created_at timestamptz not null default now()
);
create index if not exists ix_team_message_attachments_message_id on team_message_attachments(message_id);
create index if not exists ix_team_message_attachments_uploaded_by on team_message_attachments(uploaded_by_user_id);
create index if not exists ix_team_message_attachments_sha256 on team_message_attachments(sha256);
alter table team_message_attachments enable row level security;

commit;
