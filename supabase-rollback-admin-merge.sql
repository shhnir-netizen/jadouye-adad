-- Review before use. Disabling merge while aliases exist would let old devices
-- recreate duplicate profiles and break event routing. This script therefore
-- refuses to remove the mechanism if ANY merge has created aliases.
-- A rollback after real merges needs a separately reviewed recovery plan and
-- an independently verified backup; it is deliberately not automated here.
begin;
-- Prevent concurrent writes or a merge from creating an alias after the check.
lock table public.students, public.activity_events, public.jad_student_aliases in access exclusive mode;
do $$
begin
  if exists (select 1 from public.jad_student_aliases) then
    raise exception 'merge_rollback_blocked_existing_aliases';
  end if;
end;
$$;
drop function public.jad_merge_students(uuid, uuid);
drop trigger jad_redirect_aliased_event on public.activity_events;
drop trigger jad_block_aliased_student_insert on public.students;
drop function public.jad_redirect_aliased_event();
drop function public.jad_block_aliased_student_insert();
drop function public.jad_canonical_student(uuid);
drop table public.jad_student_aliases;
commit;
