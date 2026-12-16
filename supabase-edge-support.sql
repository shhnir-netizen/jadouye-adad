-- Run in the dedicated game project BEFORE deploying jad-api.
-- This prepares an idempotency key and a private rate-limit store for the Edge Function.
alter table public.activity_events add column if not exists client_event_id uuid;
create unique index if not exists activity_events_client_event_id_uidx on public.activity_events(client_event_id);

create table if not exists public.jad_rate_limits (
  ip_hash text primary key,
  window_start timestamptz not null,
  request_count integer not null check (request_count >= 0)
);
alter table public.jad_rate_limits enable row level security;
revoke all on public.jad_rate_limits from public, anon, authenticated;
grant select, insert, update, delete on public.jad_rate_limits to service_role;
-- Required by the live project's current table grants for inserts and idempotency.
grant select, insert on public.students, public.activity_events to service_role;

create or replace function public.jad_take_rate_limit(p_ip_hash text, p_max_requests integer, p_window_seconds integer)
returns boolean
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare current_count integer;
begin
  if auth.role() is distinct from 'service_role' or p_ip_hash is null or length(p_ip_hash) <> 64 or p_max_requests is null or p_max_requests < 1 or p_window_seconds is null or p_window_seconds < 1 then
    raise exception 'not_allowed';
  end if;
  if random() < 0.02 then
    delete from public.jad_rate_limits where window_start < now() - interval '1 day';
  end if;
  insert into public.jad_rate_limits(ip_hash, window_start, request_count)
  values (p_ip_hash, now(), 1)
  on conflict (ip_hash) do update set
    window_start = case when jad_rate_limits.window_start <= now() - make_interval(secs => p_window_seconds) then now() else jad_rate_limits.window_start end,
    request_count = case when jad_rate_limits.window_start <= now() - make_interval(secs => p_window_seconds) then 1 else jad_rate_limits.request_count + 1 end
  returning request_count into current_count;
  return current_count <= p_max_requests;
end;
$$;
revoke all on function public.jad_take_rate_limit(text, integer, integer) from public, anon, authenticated;
grant execute on function public.jad_take_rate_limit(text, integer, integer) to service_role;
