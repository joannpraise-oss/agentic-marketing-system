-- RLS checks for docs/sql/auth.sql. Run after it, in the Supabase SQL editor.
-- Needs two real accounts: replace USER_A and USER_B with their ids (Authentication → Users),
-- and ASSET_OF_B with the id of an asset owned by B (or skip that check).
-- Everything runs inside a transaction that is rolled back, so nothing is left behind.
-- Run one block at a time: a check that fails with an error is the expected result where noted.

-- 1. As A: read your own profile (1 row), not B's (0 rows).
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
SELECT user_id, free_images_used FROM public.profiles;               -- expected: only A's row
SELECT count(*) FROM public.profiles WHERE user_id = 'USER_B';        -- expected: 0
ROLLBACK;

-- 2. As A: change your name and opt-in (works, and stamps marketing_opt_in_at).
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
UPDATE public.profiles SET name = 'Check', marketing_opt_in = true WHERE user_id = 'USER_A';
SELECT name, marketing_opt_in, marketing_opt_in_at IS NOT NULL AS stamped FROM public.profiles;
ROLLBACK;

-- 3. As A: reset your own counter or upgrade your plan.
--    Expected: ERROR permission denied for table profiles (each statement).
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
UPDATE public.profiles SET free_images_used = 0 WHERE user_id = 'USER_A';
ROLLBACK;
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
UPDATE public.profiles SET plan = 'pro' WHERE user_id = 'USER_A';
ROLLBACK;

-- 4. As A: change B's name. Expected: UPDATE 0 (B's row is invisible to A).
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
UPDATE public.profiles SET name = 'Hacked' WHERE user_id = 'USER_B';
ROLLBACK;

-- 5. As A: see only your own assets. Expected: 0 rows not owned by A.
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
SELECT count(*) FROM public.asset WHERE user_id IS DISTINCT FROM 'USER_A';
ROLLBACK;

-- 6. As A: leave general feedback (works), then try to read it back (0 rows).
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
INSERT INTO public.feedback (user_id, kind, message, reason) VALUES ('USER_A', 'general', 'check', 'page:create');
ROLLBACK;
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
SELECT count(*) FROM public.feedback;    -- expected: ERROR permission denied for table feedback
ROLLBACK;

-- 7. As A: feedback in B's name, or rating B's asset.
--    Expected: ERROR new row violates row-level security policy (each statement).
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
INSERT INTO public.feedback (user_id, kind, message) VALUES ('USER_B', 'general', 'not me');
ROLLBACK;
BEGIN;
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub": "USER_A", "role": "authenticated"}', true);
INSERT INTO public.feedback (user_id, kind, rating, asset_id) VALUES ('USER_A', 'image_rating', -1, ASSET_OF_B);
ROLLBACK;

-- 8. Signed out (anon key): nothing at all. Expected: ERROR permission denied (each statement).
BEGIN;
SET LOCAL ROLE anon;
SELECT count(*) FROM public.profiles;
ROLLBACK;
BEGIN;
SET LOCAL ROLE anon;
INSERT INTO public.feedback (user_id, kind, message) VALUES ('USER_A', 'general', 'anon');
ROLLBACK;

-- 9. The signup trigger, after signing up two new test accounts in the app:
--    an email sign-up with the box ticked: marketing_opt_in true, stamped, onboarded_at set;
--    a Google sign-up: marketing_opt_in false, onboarded_at NULL (the welcome card asks).
SELECT p.email, u.raw_app_meta_data->>'provider' AS provider, p.marketing_opt_in,
       p.marketing_opt_in_at IS NOT NULL AS stamped, p.onboarded_at IS NOT NULL AS onboarded
FROM public.profiles p JOIN auth.users u ON u.id = p.user_id
ORDER BY p.created_at DESC LIMIT 5;
