-- Jadoo-ye Adad: initialize ONLY in a new, dedicated Supabase project.
-- This script creates new tables; it does not alter or delete existing tables.
create extension if not exists pgcrypto;

create table if not exists public.admin_users (
  user_id uuid primary key references auth.users(id) on delete cascade,
  created_at timestamptz not null default now()
);

create table if not exists public.students (
  id uuid primary key,
  full_name text not null check (length(full_name) between 2 and 160),
  school text not null check (length(school) between 1 and 200),
  class_name text not null check (length(class_name) between 1 and 80),
  teacher text not null check (length(teacher) between 1 and 160),
  device_info jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);

create table if not exists public.activity_events (
  id uuid primary key default gen_random_uuid(),
  student_id uuid not null references public.students(id) on delete cascade,
  session_id uuid not null,
  game_id uuid,
  event_type text not null check (event_type in (
    'session_start','session_end','heartbeat','game_start','game_end','wrong_answer'
  )),
  game_name text,
  operation text check (operation is null or operation in ('multiply','divide')),
  occurred_at timestamptz not null default now(),
  details jsonb not null default '{}'::jsonb
);
create index if not exists activity_events_student_time_idx on public.activity_events(student_id, occurred_at desc);
create index if not exists activity_events_session_idx on public.activity_events(session_id, occurred_at);
create index if not exists activity_events_game_idx on public.activity_events(game_id, occurred_at);

create or replace function public.jad_is_admin()
returns boolean language sql stable security definer
set search_path = public, pg_temp
as $$ select exists (select 1 from public.admin_users a where a.user_id = auth.uid()); $$;
revoke all on function public.jad_is_admin() from public, anon;
grant execute on function public.jad_is_admin() to authenticated;

alter table public.admin_users enable row level security;
alter table public.students enable row level security;
alter table public.activity_events enable row level security;

-- Admins can only check their own admin membership. Membership is inserted manually by the project owner.
drop policy if exists admin_users_read_self on public.admin_users;
create policy admin_users_read_self on public.admin_users for select to authenticated using (user_id = auth.uid());

-- The public game can submit student profiles/events but cannot read, update or delete them.
drop policy if exists students_public_insert on public.students;
create policy students_public_insert on public.students for insert to anon, authenticated with check (true);
drop policy if exists events_public_insert on public.activity_events;
create policy events_public_insert on public.activity_events for insert to anon, authenticated with check (true);

-- Only authenticated users manually enrolled in admin_users can read data.
drop policy if exists students_admin_read on public.students;
create policy students_admin_read on public.students for select to authenticated using (public.jad_is_admin());
drop policy if exists events_admin_read on public.activity_events;
create policy events_admin_read on public.activity_events for select to authenticated using (public.jad_is_admin());

revoke all on public.admin_users, public.students, public.activity_events from public;
grant select on public.admin_users to authenticated;
grant insert on public.students, public.activity_events to anon, authenticated;
grant select on public.students, public.activity_events to authenticated;

-- Enable live updates for the admin dashboard (idempotent).
do $$
begin
  if not exists (select 1 from pg_publication_tables where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'students') then
    alter publication supabase_realtime add table public.students;
  end if;
  if not exists (select 1 from pg_publication_tables where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'activity_events') then
    alter publication supabase_realtime add table public.activity_events;
  end if;
end $$;
