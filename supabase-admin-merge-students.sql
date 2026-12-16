-- Safe, atomic merge of two student profiles. Run in the dedicated game project.
-- p_keep_student_id remains the canonical profile; all activity history is reassigned before the duplicate is removed.
create or replace function public.jad_merge_students(
  p_keep_student_id uuid,
  p_duplicate_student_id uuid
)
returns void
language plpgsql
security definer
set search_path = public, pg_temp
as $$
begin
  if not public.jad_is_admin() then
    raise exception 'admin_only';
  end if;
  if p_keep_student_id is null or p_duplicate_student_id is null or p_keep_student_id = p_duplicate_student_id then
    raise exception 'invalid_merge_ids';
  end if;
  perform 1 from public.students where id in (p_keep_student_id, p_duplicate_student_id) for update;
  if (select count(*) from public.students where id in (p_keep_student_id, p_duplicate_student_id)) <> 2 then
    raise exception 'student_not_found';
  end if;

  -- Preserve both device snapshots while keeping the selected profile's main fields.
  update public.students keep
  set device_info = jsonb_set(
    coalesce(keep.device_info, '{}'::jsonb),
    '{merged_devices}',
    coalesce(keep.device_info->'merged_devices', '[]'::jsonb) || jsonb_build_array(duplicate.device_info),
    true
  )
  from public.students duplicate
  where keep.id = p_keep_student_id and duplicate.id = p_duplicate_student_id;

  update public.activity_events
  set student_id = p_keep_student_id
  where student_id = p_duplicate_student_id;

  delete from public.students where id = p_duplicate_student_id;
end;
$$;
revoke all on function public.jad_merge_students(uuid, uuid) from public, anon;
grant execute on function public.jad_merge_students(uuid, uuid) to authenticated;
