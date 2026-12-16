-- Emergency rollback for jad_secure_ingestion_v1 based on the live grants and
-- policies inspected before the migration. This deliberately re-opens direct
-- public INSERT and weakens validation/rate limits. Use only for recovery.
-- Existing admin SELECT/DELETE policies and service_role grants are untouched.
begin;
grant insert on public.students, public.activity_events to anon, authenticated;
create policy students_public_insert on public.students as permissive for insert to anon, authenticated with check (true);
create policy events_public_insert on public.activity_events as permissive for insert to anon, authenticated with check (true);
commit;
