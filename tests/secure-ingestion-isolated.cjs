// Requires @electric-sql/pglite; runs only against an in-memory database.
const { PGlite } = require('@electric-sql/pglite');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
(async () => {
  const db = new PGlite();
  await db.exec(`
    create role anon; create role authenticated; create role service_role;
    create table public.students(id uuid primary key);
    create table public.activity_events(id uuid primary key);
    alter table public.students enable row level security;
    alter table public.activity_events enable row level security;
    grant select,insert,update,delete on public.students,public.activity_events to anon,authenticated;
    create policy students_public_insert on public.students for insert to anon,authenticated with check (true);
    create policy events_public_insert on public.activity_events for insert to anon,authenticated with check (true);
    create policy students_admin_delete on public.students for delete to authenticated using (false);
  `);
  await db.exec(fs.readFileSync(path.join(__dirname, '..', 'supabase-secure-ingestion.sql'), 'utf8'));
  const { rows: [r] } = await db.query(`select
    has_table_privilege('anon','public.students','insert') as anon_student_insert,
    has_table_privilege('authenticated','public.activity_events','insert') as auth_event_insert,
    has_table_privilege('authenticated','public.students','delete') as auth_student_delete,
    has_table_privilege('anon','public.students','delete') as anon_student_delete,
    has_table_privilege('service_role','public.students','insert') as service_student_insert,
    has_table_privilege('service_role','public.activity_events','insert') as service_event_insert,
    exists(select 1 from pg_policies where schemaname='public' and policyname='students_admin_delete') as admin_delete_policy,
    exists(select 1 from pg_policies where schemaname='public' and policyname in ('students_public_insert','events_public_insert')) as public_insert_policy`);
  assert.deepEqual(r, { anon_student_insert:false, auth_event_insert:false, auth_student_delete:true, anon_student_delete:false, service_student_insert:true, service_event_insert:true, admin_delete_policy:true, public_insert_policy:false });
  await db.exec(fs.readFileSync(path.join(__dirname, '..', 'supabase-rollback-secure-ingestion.sql'), 'utf8'));
  const { rows: [restored] } = await db.query(`select
    has_table_privilege('anon','public.students','insert') as anon_student_insert,
    has_table_privilege('authenticated','public.activity_events','insert') as auth_event_insert,
    (select count(*)::integer from pg_policies where schemaname='public' and policyname in ('students_public_insert','events_public_insert')) as policies`);
  assert.deepEqual(restored, { anon_student_insert: true, auth_event_insert: true, policies: 2 });
  await db.close();
  console.log('Secure ingestion permissions and rollback test passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
