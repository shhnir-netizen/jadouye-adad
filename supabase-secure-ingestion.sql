-- Run ONLY after the secure Edge Function has been deployed and the updated browser code is live and verified.
-- This closes the legacy direct-write path for anonymous/authenticated browser clients.
-- The service-role Edge Function remains able to insert validated events.

drop policy if exists students_public_insert on public.students;
drop policy if exists events_public_insert on public.activity_events;
revoke insert, update on public.students, public.activity_events from anon, authenticated;
revoke delete on public.students, public.activity_events from anon;
-- Preserve the existing authenticated student DELETE grant and its admin-only
-- RLS policy. Closing event ingestion must not silently change admin deletion.
revoke delete on public.activity_events from authenticated;
grant insert on public.students, public.activity_events to service_role;
