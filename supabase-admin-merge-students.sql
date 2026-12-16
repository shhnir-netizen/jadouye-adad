-- NOT YET DEPLOYED. Review and test on an isolated database before applying.
-- Never execute a real merge without a data backup, an impact preview and approval.
-- Aliases survive a merge so old devices cannot recreate the duplicate profile;
-- new and legacy event inserts are redirected to the retained profile.
-- Canonical students with aliases cannot be deleted until aliases are handled
-- separately, because the foreign key deliberately uses ON DELETE RESTRICT.

create table public.jad_student_aliases (
  duplicate_student_id uuid primary key,
  canonical_student_id uuid not null references public.students(id) on delete restrict,
  check (duplicate_student_id <> canonical_student_id)
);
alter table public.jad_student_aliases enable row level security;
revoke all on public.jad_student_aliases from public, anon, authenticated;

-- Locks coordinate incoming registrations/events with merges. The resolver is
-- deliberately bounded to fail closed if an inconsistent cycle is introduced.
create function public.jad_canonical_student(p_id uuid)
returns uuid language plpgsql volatile security definer
set search_path = public, pg_temp
as $$
declare current_id uuid := p_id; next_id uuid; seen uuid[] := '{}';
begin
  if current_id is null then raise exception 'invalid_student_id'; end if;
  for i in 1..64 loop
    if current_id = any(seen) then raise exception 'student_alias_cycle'; end if;
    seen := array_append(seen, current_id);
    perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('jad-student:' || current_id::text, 0));
    select canonical_student_id into next_id from public.jad_student_aliases where duplicate_student_id = current_id;
    if next_id is null then return current_id; end if;
    current_id := next_id;
  end loop;
  raise exception 'student_alias_chain_too_long';
end;
$$;
revoke all on function public.jad_canonical_student(uuid) from public, anon, authenticated;

create function public.jad_block_aliased_student_insert()
returns trigger language plpgsql security definer set search_path = public, pg_temp
as $$
begin
  -- Suppress stale registration; the corresponding events are redirected below.
  if public.jad_canonical_student(new.id) <> new.id then return null; end if;
  return new;
end;
$$;
revoke all on function public.jad_block_aliased_student_insert() from public, anon, authenticated;
create trigger jad_block_aliased_student_insert before insert on public.students
for each row execute function public.jad_block_aliased_student_insert();

create function public.jad_redirect_aliased_event()
returns trigger language plpgsql security definer set search_path = public, pg_temp
as $$
begin
  new.student_id := public.jad_canonical_student(new.student_id);
  return new;
end;
$$;
revoke all on function public.jad_redirect_aliased_event() from public, anon, authenticated;
create trigger jad_redirect_aliased_event before insert or update of student_id on public.activity_events
for each row execute function public.jad_redirect_aliased_event();

create function public.jad_merge_students(p_keep_student_id uuid, p_duplicate_student_id uuid)
returns void language plpgsql security definer set search_path = public, pg_temp
as $$
begin
  if public.jad_is_admin() is not true then raise exception 'admin_only'; end if;
  if p_keep_student_id is null or p_duplicate_student_id is null or p_keep_student_id = p_duplicate_student_id then
    raise exception 'invalid_merge_ids';
  end if;
  -- Consistent order prevents two direct merges of the same IDs from racing.
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('jad-student:' || x.id::text, 0))
  from (select id from unnest(array[p_keep_student_id, p_duplicate_student_id]) as ids(id) order by id) x;
  perform 1 from public.students where id in (p_keep_student_id, p_duplicate_student_id) order by id for update;
  if (select count(*) from public.students where id in (p_keep_student_id, p_duplicate_student_id)) <> 2 then
    raise exception 'student_not_found';
  end if;
  if exists (select 1 from public.jad_student_aliases where duplicate_student_id in (p_keep_student_id, p_duplicate_student_id)) then
    raise exception 'student_already_aliased';
  end if;
  -- Fail closed if a new foreign key could cause unexpected loss or an incomplete transfer.
  if exists (select 1 from pg_catalog.pg_constraint c
    where c.contype = 'f' and c.confrelid = 'public.students'::regclass
      and c.conrelid not in ('public.activity_events'::regclass, 'public.jad_student_aliases'::regclass)) then
    raise exception 'unsupported_student_reference';
  end if;

  update public.students keep
  set device_info = jsonb_set(
    case when jsonb_typeof(keep.device_info) = 'object' then keep.device_info
         else jsonb_build_object('original_device_info', keep.device_info) end,
    '{merged_devices}',
    (case when jsonb_typeof(keep.device_info->'merged_devices') = 'array' then keep.device_info->'merged_devices'
          when keep.device_info->'merged_devices' is not null then jsonb_build_array(keep.device_info->'merged_devices')
          else '[]'::jsonb end) || jsonb_build_array(duplicate.device_info), true)
  from public.students duplicate
  where keep.id = p_keep_student_id and duplicate.id = p_duplicate_student_id;

  update public.jad_student_aliases set canonical_student_id = p_keep_student_id where canonical_student_id = p_duplicate_student_id;
  insert into public.jad_student_aliases(duplicate_student_id, canonical_student_id) values (p_duplicate_student_id, p_keep_student_id);
  update public.activity_events set student_id = p_keep_student_id where student_id = p_duplicate_student_id;
  delete from public.students where id = p_duplicate_student_id;
end;
$$;
revoke all on function public.jad_merge_students(uuid, uuid) from public, anon;
grant execute on function public.jad_merge_students(uuid, uuid) to authenticated;
