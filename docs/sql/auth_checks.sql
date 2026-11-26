-- RLS checks for docs/sql/auth.sql, run after it. Paste the whole file into the Supabase SQL editor
-- and run it once. The result is one row: PASS or FAIL, how many checks passed, and what failed.
--
-- It needs two accounts in Authentication → Users and picks the two oldest as A and B, so there is
-- nothing to fill in. Every check runs as a signed-in user (or signed out) in its own savepoint and
-- is always rolled back, so nothing it writes is kept. The checks table is dropped at the end.

CREATE TEMP TABLE auth_check_results (n numeric, name text, ok boolean, detail text) ON COMMIT DROP;

DO $$
DECLARE
  a uuid;
  b uuid;
  other_asset integer;   -- any asset A doesn't own (pre-login assets have no owner)
  claims_a text;
  err text;
  n1 bigint; n2 bigint; n3 bigint;
  who text;
  uid uuid;
  was_opted_in boolean;
  now_opted_in boolean;
  stamped boolean;
  new_name text;
BEGIN
  SELECT id INTO a FROM auth.users ORDER BY created_at LIMIT 1;
  SELECT id INTO b FROM auth.users ORDER BY created_at OFFSET 1 LIMIT 1;
  IF b IS NULL THEN
    INSERT INTO auth_check_results VALUES (0, 'needs two accounts in Authentication → Users', false, NULL);
    RETURN;
  END IF;
  claims_a := json_build_object('sub', a, 'role', 'authenticated')::text;
  SELECT id INTO other_asset FROM public.asset WHERE user_id IS DISTINCT FROM a LIMIT 1;

  -- Each block below ends with RAISE ... 'BKCHK', which rolls back everything inside it (the role,
  -- the claims and any write). Variables keep their values, and are recorded after the block.

  -- 1. As A: see exactly your own profile.
  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    who := current_user;
    uid := auth.uid();
    SELECT count(*) INTO n1 FROM public.profiles;
    SELECT count(*) INTO n2 FROM public.profiles WHERE user_id = a;
    SELECT count(*) INTO n3 FROM public.profiles WHERE user_id = b;
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES
    (1.1, 'checks really run as signed-in user A', err IS NULL AND who = 'authenticated' AND uid = a,
     coalesce(err, format('role %s, auth.uid() %s', who, uid))),
    (1.2, 'A sees only their own profile', err IS NULL AND n1 = 1 AND n2 = 1 AND n3 = 0,
     coalesce(err, format('%s visible, own %s, B''s %s', n1, n2, n3)));

  -- 2. As A: change name and opt-in; the opt-in time is stamped or cleared to match.
  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    SELECT marketing_opt_in INTO was_opted_in FROM public.profiles WHERE user_id = a;
    UPDATE public.profiles SET name = 'RLS check', marketing_opt_in = NOT was_opted_in WHERE user_id = a;
    GET DIAGNOSTICS n1 = ROW_COUNT;
    SELECT name, marketing_opt_in, marketing_opt_in_at IS NOT NULL
      INTO new_name, now_opted_in, stamped FROM public.profiles WHERE user_id = a;
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES
    (2, 'A can change own name and opt-in (time stamped)',
     err IS NULL AND n1 = 1 AND new_name = 'RLS check' AND now_opted_in = NOT was_opted_in AND stamped = now_opted_in,
     coalesce(err, format('%s row, opt-in %s → %s, stamped %s', n1, was_opted_in, now_opted_in, stamped)));

  -- 3. As A: the backend-only columns. Expected: permission denied.
  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    UPDATE public.profiles SET free_images_used = 0 WHERE user_id = a;
    err := 'allowed';
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES (3.1, 'A cannot reset own free_images_used', err LIKE 'permission denied%', err);

  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    UPDATE public.profiles SET plan = 'pro' WHERE user_id = a;
    err := 'allowed';
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES (3.2, 'A cannot upgrade own plan', err LIKE 'permission denied%', err);

  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    UPDATE public.profiles SET email = 'rls-check@example.com' WHERE user_id = a;
    err := 'allowed';
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES (3.3, 'A cannot change own profile email', err LIKE 'permission denied%', err);

  -- 4. As A: change B's name. Expected: 0 rows (B's row is invisible to A).
  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    UPDATE public.profiles SET name = 'Hacked' WHERE user_id = b;
    GET DIAGNOSTICS n1 = ROW_COUNT;
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES
    (4, 'A cannot change B''s profile', err IS NULL AND n1 = 0, coalesce(err, format('%s rows changed', n1)));

  -- 5. As A: only your own assets; campaigns and analyses not at all (0 rows or permission denied).
  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    SELECT count(*) INTO n1 FROM public.asset WHERE user_id IS DISTINCT FROM a;
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  SELECT count(*) INTO n2 FROM public.asset WHERE user_id IS DISTINCT FROM a;
  INSERT INTO auth_check_results VALUES
    (5.1, 'A sees no assets but their own', (err IS NULL AND n1 = 0) OR err LIKE 'permission denied%',
     coalesce(err, format('%s of %s others'' assets visible', n1, n2)));

  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    SELECT (SELECT count(*) FROM public.campaign) + (SELECT count(*) FROM public.analysisresult) INTO n1;
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES
    (5.2, 'A cannot read campaigns or analyses', (err IS NULL AND n1 = 0) OR err LIKE 'permission denied%',
     coalesce(err, format('%s rows visible', n1)));

  -- 6. As A: leave feedback (works), but never read any back (permission denied).
  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    INSERT INTO public.feedback (user_id, kind, message, reason) VALUES (a, 'general', 'RLS check', 'page:create');
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES (6.1, 'A can leave feedback', err IS NULL, err);

  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    SELECT count(*) INTO n1 FROM public.feedback;
    err := 'allowed';
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES (6.2, 'A cannot read feedback', err LIKE 'permission denied%', err);

  -- 7. As A: feedback in B's name, or rating an asset that isn't A's. Expected: refused by the policy.
  err := NULL;
  BEGIN
    SET LOCAL ROLE authenticated;
    PERFORM set_config('request.jwt.claims', claims_a, true);
    INSERT INTO public.feedback (user_id, kind, message) VALUES (b, 'general', 'not me');
    err := 'allowed';
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES
    (7.1, 'A cannot leave feedback as B', err LIKE 'new row violates row-level security policy%', err);

  IF other_asset IS NULL THEN
    INSERT INTO auth_check_results VALUES
      (7.2, 'A cannot rate someone else''s image', NULL, 'skipped: no asset that A doesn''t own');
  ELSE
    err := NULL;
    BEGIN
      SET LOCAL ROLE authenticated;
      PERFORM set_config('request.jwt.claims', claims_a, true);
      INSERT INTO public.feedback (user_id, kind, rating, asset_id) VALUES (a, 'image_rating', -1, other_asset);
      err := 'allowed';
      RAISE EXCEPTION USING ERRCODE = 'BKCHK';
    EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
    END;
    INSERT INTO auth_check_results VALUES
      (7.2, 'A cannot rate someone else''s image',
       err LIKE 'new row violates row-level security policy%' OR err LIKE 'permission denied%', err);
  END IF;

  -- 8. Signed out: no profiles, no feedback, no assets.
  err := NULL;
  BEGIN
    SET LOCAL ROLE anon;
    SELECT count(*) INTO n1 FROM public.profiles;
    err := 'allowed';
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES (8.1, 'signed out: cannot read profiles', err LIKE 'permission denied%', err);

  err := NULL;
  BEGIN
    SET LOCAL ROLE anon;
    INSERT INTO public.feedback (user_id, kind, message) VALUES (a, 'general', 'anon');
    err := 'allowed';
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES (8.2, 'signed out: cannot leave feedback', err LIKE 'permission denied%', err);

  err := NULL;
  BEGIN
    SET LOCAL ROLE anon;
    SELECT count(*) INTO n1 FROM public.asset;
    RAISE EXCEPTION USING ERRCODE = 'BKCHK';
  EXCEPTION WHEN SQLSTATE 'BKCHK' THEN NULL; WHEN OTHERS THEN err := SQLERRM;
  END;
  INSERT INTO auth_check_results VALUES
    (8.3, 'signed out: cannot read assets', (err IS NULL AND n1 = 0) OR err LIKE 'permission denied%',
     coalesce(err, format('%s rows visible', n1)));

  -- 9. Every account has a profile (the signup trigger and the backfill worked).
  SELECT count(*) INTO n1 FROM auth.users u WHERE NOT EXISTS (SELECT 1 FROM public.profiles p WHERE p.user_id = u.id);
  INSERT INTO auth_check_results VALUES (9, 'every account has a profile', n1 = 0, format('%s missing', n1));

  -- 10. The trigger functions can't be called from the browser.
  INSERT INTO auth_check_results VALUES (10, 'signup triggers not callable by users',
    NOT has_function_privilege('authenticated', 'public.handle_new_user()', 'EXECUTE')
      AND NOT has_function_privilege('anon', 'public.handle_new_user()', 'EXECUTE')
      AND NOT has_function_privilege('authenticated', 'public.handle_user_email_change()', 'EXECUTE')
      AND NOT has_function_privilege('anon', 'public.handle_user_email_change()', 'EXECUTE'),
    NULL);
END $$;

-- The one row to read. "failed" lists each failing check with what actually happened.
SELECT
  CASE WHEN bool_and(ok) IS NOT FALSE AND count(*) FILTER (WHERE ok) > 0 THEN 'PASS' ELSE 'FAIL' END AS result,
  format('%s of %s', count(*) FILTER (WHERE ok), count(*) FILTER (WHERE ok IS NOT NULL)) AS passed,
  coalesce(string_agg(format('%s %s: %s', n, name, coalesce(detail, '')), ' | ' ORDER BY n)
           FILTER (WHERE ok IS NOT TRUE), '') AS failed_or_skipped
FROM auth_check_results;
