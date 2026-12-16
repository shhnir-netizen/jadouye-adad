const {PGlite}=require('@electric-sql/pglite');const fs=require('fs'),path=require('path'),assert=require('assert/strict');
(async()=>{const db=new PGlite();await db.exec(`create role anon; create role authenticated; create schema auth; create function auth.uid() returns uuid language sql stable as $$ select nullif(current_setting('request.test_uid',true),'')::uuid $$;
create table public.admin_users (user_id uuid primary key); create table public.students (id uuid primary key,device_info jsonb not null default '{}'); create table public.activity_events (id uuid primary key,student_id uuid not null references public.students(id) on delete cascade);
create function public.jad_is_admin() returns boolean language sql stable security definer set search_path=public,pg_temp as $$select exists(select 1 from public.admin_users where user_id=auth.uid())$$;
alter table public.students enable row level security; alter table public.activity_events enable row level security; alter table public.admin_users enable row level security;
create policy students_public_insert on public.students for insert to anon, authenticated with check (true);
create policy events_public_insert on public.activity_events for insert to anon, authenticated with check (true);`);
await db.exec(fs.readFileSync(path.join(__dirname,'..','supabase-admin-merge-students.sql'),'utf8'));
const rollback=fs.readFileSync(path.join(__dirname,'..','supabase-rollback-admin-merge.sql'),'utf8');
await db.exec(rollback);let check=await db.query("select to_regclass('public.jad_student_aliases') as table_name");assert.equal(check.rows[0].table_name,null);
await db.exec(fs.readFileSync(path.join(__dirname,'..','supabase-admin-merge-students.sql'),'utf8'));
const a='11111111-1111-4111-8111-111111111111',b='22222222-2222-4222-8222-222222222222',c='33333333-3333-4333-8333-333333333333',admin='aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
await db.exec(`insert into public.students(id,device_info) values ('${a}','{"device":"A"}'),('${b}','{"device":"B"}'),('${c}','{"device":"C"}');insert into public.activity_events values ('aaaaaaaa-0000-4000-8000-000000000001','${b}'); insert into public.admin_users values ('${admin}');`);
await db.exec('set role authenticated');
try{await db.exec(`select public.jad_merge_students('${a}','${b}')`);throw Error('non-admin allowed')}catch(e){assert.match(e.message,/admin_only/)}
await db.exec('reset role; set role anon');
try{await db.exec(`select public.jad_merge_students('${a}','${b}')`);throw Error('anonymous merge allowed')}catch(e){assert.match(e.message,/permission denied/)}
try{await db.exec('select * from public.jad_student_aliases');throw Error('anonymous alias access allowed')}catch(e){assert.match(e.message,/permission denied/)}
await db.exec('reset role');
await db.exec(`grant usage on schema public,auth to anon,authenticated; grant insert,select on public.students,public.activity_events to anon,authenticated; set role authenticated; set request.test_uid='${admin}'; select public.jad_merge_students('${a}','${b}'); reset role;`);
let q=await db.query('select count(*)::int as n from public.students');assert.equal(q.rows[0].n,2);q=await db.query('select student_id from public.activity_events');assert.equal(q.rows[0].student_id,a);
await db.exec(`set role anon; insert into public.students(id) values ('${b}'); insert into public.activity_events values ('aaaaaaaa-0000-4000-8000-000000000002','${b}'); reset role;`);q=await db.query(`select count(*)::int as n from public.students where id='${b}'`);assert.equal(q.rows[0].n,0);q=await db.query('select count(*)::int as n from public.activity_events where student_id=$1',[a]);assert.equal(q.rows[0].n,2);
await db.exec(`select public.jad_merge_students('${c}','${a}'); insert into public.activity_events values ('aaaaaaaa-0000-4000-8000-000000000003','${b}');`);q=await db.query('select count(*)::int as n from public.activity_events where student_id=$1',[c]);assert.equal(q.rows[0].n,3);q=await db.query('select device_info from public.students where id=$1',[c]);assert.ok(JSON.stringify(q.rows[0].device_info).includes('B'));
try{await db.exec(`delete from public.students where id='${c}'`);throw Error('alias delete restriction missing')}catch(e){assert.match(e.message,/foreign key/)}
await db.exec(`create table public.extra_student_data (student_id uuid references public.students(id) on delete cascade); insert into public.students(id) values ('44444444-4444-4444-8444-444444444444');`);
try{await db.exec(`select public.jad_merge_students('${c}','44444444-4444-4444-8444-444444444444')`);throw Error('unsupported foreign key allowed')}catch(e){assert.match(e.message,/unsupported_student_reference/)}
q=await db.query('select count(*)::int as n from public.students');assert.equal(q.rows[0].n,2);
try{await db.exec(rollback);throw Error('rollback with aliases allowed')}catch(e){assert.match(e.message,/merge_rollback_blocked_existing_aliases/);await db.exec('rollback')}
q=await db.query("select count(*)::int as n from public.jad_student_aliases");assert.equal(q.rows[0].n,2);
console.log('PASS isolated database: authorization, transfer, stale registration, stale events, chained merge, device preservation, deletion restriction');await db.close();})().catch(e=>{console.error(e.stack);process.exitCode=1});
