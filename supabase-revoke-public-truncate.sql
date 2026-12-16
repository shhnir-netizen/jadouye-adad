-- Remove only TRUNCATE from browser roles. No table rows are touched.
-- Admin SELECT/DELETE and service_role privileges are deliberately unchanged.
revoke truncate on public.students, public.activity_events, public.admin_users from anon, authenticated;
