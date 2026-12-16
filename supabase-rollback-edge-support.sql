-- Rollback plan for jad_edge_support_v1, only after disabling jad-api and confirming
-- the new event ID and limiter data are no longer needed. This is destructive to
-- the newly added client_event_id values and limiter records; review before use.
-- The old public INSERT policies and grants are intentionally unchanged by the migration.
revoke select, insert on public.students, public.activity_events from service_role;
drop function if exists public.jad_take_rate_limit(text, integer, integer);
drop table if exists public.jad_rate_limits;
drop index if exists public.activity_events_client_event_id_uidx;
alter table public.activity_events drop column if exists client_event_id;
