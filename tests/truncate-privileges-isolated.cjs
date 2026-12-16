// Requires @electric-sql/pglite. All database contents are synthetic.
const { PGlite } = require('@electric-sql/pglite');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
(async () => {
  const db = new PGlite();
  await db.exec(`create role anon; create role authenticated; create role service_role;
    create table public.students(id integer primary key);
    create table public.activity_events(id integer primary key);
    create table public.admin_users(id integer primary key);
    insert into public.students values (1); insert into public.activity_events values (1); insert into public.admin_users values (1);
    grant truncate on public.students,public.activity_events,public.admin_users to anon,authenticated,service_role;
    grant select,delete on public.students to authenticated;
    grant select on public.activity_events,public.admin_users to authenticated;`);
  await db.exec(fs.readFileSync(path.join(__dirname, '..', 'supabase-revoke-public-truncate.sql'), 'utf8'));
  let {rows} = await db.query(`select r, t, has_table_privilege(r,t,'truncate') as allowed from unnest(array['anon','authenticated','service_role']) r cross join unnest(array['public.students','public.activity_events','public.admin_users']) t order by r,t`);
  for (const row of rows) assert.equal(row.allowed, row.r === 'service_role');
  let {rows: [r]} = await db.query(`select has_table_privilege('authenticated','public.students','select') as read_ok, has_table_privilege('authenticated','public.students','delete') as delete_ok, (select count(*)::integer from public.students) as n`);
  assert.deepEqual(r, {read_ok: true, delete_ok: true, n: 1});
  await db.exec(fs.readFileSync(path.join(__dirname, '..', 'supabase-rollback-public-truncate.sql'), 'utf8'));
  ({rows} = await db.query(`select r, t, has_table_privilege(r,t,'truncate') as allowed from unnest(array['anon','authenticated','service_role']) r cross join unnest(array['public.students','public.activity_events','public.admin_users']) t`));
  assert.ok(rows.every(row => row.allowed));
  await db.close();
  console.log('TRUNCATE privilege and rollback tests passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
