-- Emergency rollback only: this restores the six TRUNCATE grants that were
-- present before jad_revoke_public_truncate_v1. RLS does not protect TRUNCATE;
-- restoring these grants weakens security and must be reviewed before use.
grant truncate on public.students, public.activity_events, public.admin_users to anon, authenticated;
