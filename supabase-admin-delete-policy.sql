-- Run once in the dedicated Jadoo-ye Adad Supabase project's SQL Editor.
-- This enables destructive dashboard controls only for authenticated admin_users.
-- Deleting a student cascades to their activity_events (students FK ON DELETE CASCADE).

drop policy if exists students_admin_delete on public.students;
create policy students_admin_delete
  on public.students
  for delete
  to authenticated
  using (public.jad_is_admin());

grant delete on public.students to authenticated;
