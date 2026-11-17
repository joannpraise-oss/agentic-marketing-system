-- Logins, free quota, profiles and feedback. Run in the Supabase SQL editor, one step at a time,
-- in this order. Deploy the backend only after step C has run: from then on it writes asset.user_id
-- and profiles.free_images_used.

-- ============================================================================================
-- 0. Checks (read-only). Run first and compare with the expected results.
-- ============================================================================================

-- Expected: the backend's role (DATABASE_URL's user, normally postgres) bypasses RLS: true.
-- If false, enabling RLS on asset in step A would stop the backend writing assets. Stop and say so.
SELECT rolname, rolbypassrls FROM pg_roles WHERE rolname = 'postgres';

-- Expected: analysisresult, asset, campaign (and nothing named profiles or feedback yet).
SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY 1;

-- Expected: asset.id is integer (feedback.asset_id references it).
SELECT column_name, data_type FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'asset' AND column_name IN ('id', 'user_id');


-- ============================================================================================
-- A. Asset ownership
-- ============================================================================================

ALTER TABLE public.asset ADD COLUMN user_id uuid REFERENCES auth.users(id) ON DELETE SET NULL;
CREATE INDEX asset_user_created_idx ON public.asset (user_id, created_at);  -- per-user daily cap

-- Signed-in users can read only their own assets. No insert/update/delete policies:
-- only the backend (postgres role, bypasses RLS) writes.
ALTER TABLE public.asset ENABLE ROW LEVEL SECURITY;
CREATE POLICY asset_select_own ON public.asset
  FOR SELECT TO authenticated
  USING ((SELECT auth.uid()) = user_id);

-- Not readable from the browser at all (RLS on, no policies).
ALTER TABLE public.campaign ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.analysisresult ENABLE ROW LEVEL SECURITY;


-- ============================================================================================
-- B. Profiles, created on signup
-- ============================================================================================

CREATE TABLE public.profiles (
  user_id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
  email text NOT NULL,
  name text CHECK (char_length(name) <= 100),
  created_at timestamptz NOT NULL DEFAULT now(),
  marketing_opt_in boolean NOT NULL DEFAULT false,
  marketing_opt_in_at timestamptz,          -- when consent was given
  free_images_used integer NOT NULL DEFAULT 0 CHECK (free_images_used >= 0),
  plan text NOT NULL DEFAULT 'free' CHECK (plan IN ('free', 'pro')),
  onboarded_at timestamptz                  -- NULL = Google user who hasn't seen the welcome card
);

-- Fail-open: if the profile can't be made, the account is still created and a warning goes to the
-- Postgres logs (Supabase → Logs → Postgres, search "handle_new_user"). The backend then creates the
-- missing profile on first use and logs "Profile was missing for user ..." on Railway.
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
DECLARE
  is_email boolean;
  opted_in boolean;
BEGIN
  BEGIN
    is_email := coalesce(NEW.raw_app_meta_data->>'provider', 'email') = 'email';
    -- Only the email sign-up form sends marketing_opt_in; Google sign-ups answer on the welcome card.
    -- Only a JSON true opts in: false, "true", "yes", null or anything else is false, never an error.
    opted_in := is_email AND coalesce(NEW.raw_user_meta_data->'marketing_opt_in' = 'true'::jsonb, false);

    INSERT INTO public.profiles (user_id, email, name, marketing_opt_in, marketing_opt_in_at, onboarded_at)
    VALUES (
      NEW.id,
      NEW.email,
      nullif(left(trim(coalesce(NEW.raw_user_meta_data->>'name',
                                NEW.raw_user_meta_data->>'full_name')), 100), ''),
      opted_in,
      CASE WHEN opted_in THEN now() END,
      CASE WHEN is_email THEN now() END
    )
    ON CONFLICT (user_id) DO NOTHING;
  EXCEPTION WHEN OTHERS THEN
    -- The user id only: no email in the logs.
    RAISE WARNING 'handle_new_user: no profile for user %: % (SQLSTATE %)', NEW.id, SQLERRM, SQLSTATE;
  END;
  RETURN NEW;
END $$;

CREATE TRIGGER on_auth_user_created
  AFTER INSERT ON auth.users
  FOR EACH ROW EXECUTE FUNCTION public.handle_new_user();

-- Fail-open like handle_new_user: an error here never blocks the email change itself.
CREATE OR REPLACE FUNCTION public.handle_user_email_change()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = '' AS $$
BEGIN
  BEGIN
    UPDATE public.profiles SET email = NEW.email WHERE user_id = NEW.id;
  EXCEPTION WHEN OTHERS THEN
    -- The user id only: no email in the logs.
    RAISE WARNING 'handle_user_email_change: profile email not updated for user %: % (SQLSTATE %)',
      NEW.id, SQLERRM, SQLSTATE;
  END;
  RETURN NEW;
END $$;

CREATE TRIGGER on_auth_user_email_changed
  AFTER UPDATE OF email ON auth.users
  FOR EACH ROW WHEN (OLD.email IS DISTINCT FROM NEW.email)
  EXECUTE FUNCTION public.handle_user_email_change();

-- Stamp or clear the consent time whenever the opt-in changes.
CREATE OR REPLACE FUNCTION public.stamp_marketing_opt_in()
RETURNS trigger LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  IF NEW.marketing_opt_in IS DISTINCT FROM OLD.marketing_opt_in THEN
    NEW.marketing_opt_in_at := CASE WHEN NEW.marketing_opt_in THEN now() END;
  END IF;
  RETURN NEW;
END $$;

CREATE TRIGGER profiles_opt_in_stamp
  BEFORE UPDATE OF marketing_opt_in ON public.profiles
  FOR EACH ROW EXECUTE FUNCTION public.stamp_marketing_opt_in();

-- Trigger functions aren't for calling directly.
REVOKE EXECUTE ON FUNCTION public.handle_new_user() FROM public, anon, authenticated;
REVOKE EXECUTE ON FUNCTION public.handle_user_email_change() FROM public, anon, authenticated;

-- Users read their own row and change only name, opt-in and onboarded_at.
-- free_images_used, plan and email are backend-only.
ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.profiles FROM anon, authenticated;
GRANT SELECT ON public.profiles TO authenticated;
GRANT UPDATE (name, marketing_opt_in, onboarded_at) ON public.profiles TO authenticated;

CREATE POLICY profiles_select_own ON public.profiles
  FOR SELECT TO authenticated
  USING ((SELECT auth.uid()) = user_id);

CREATE POLICY profiles_update_own ON public.profiles
  FOR UPDATE TO authenticated
  USING ((SELECT auth.uid()) = user_id)
  WITH CHECK ((SELECT auth.uid()) = user_id);

-- Anyone who signed up before this ran (e.g. a test account).
INSERT INTO public.profiles (user_id, email, onboarded_at)
SELECT id, email, now() FROM auth.users
ON CONFLICT (user_id) DO NOTHING;


-- ============================================================================================
-- C. Feedback: users can insert, nobody can read from the browser
-- ============================================================================================

CREATE TABLE public.feedback (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('image_rating', 'quota_reached', 'general')),
  rating smallint CHECK (rating IN (-1, 1)),                    -- 👎 / 👍
  reason text CHECK (char_length(reason) <= 50),                -- a chip, or page:<name> for general
  message text CHECK (char_length(message) <= 2000),
  price_range text CHECK (price_range IN
    ('under_10', '10_25', '25_50', '50_100', 'over_100', 'wouldnt_pay')),
  asset_id integer REFERENCES public.asset(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (kind <> 'image_rating' OR (rating IS NOT NULL AND asset_id IS NOT NULL)),
  CHECK (kind = 'image_rating' OR rating IS NULL),
  CHECK (kind <> 'general' OR message IS NOT NULL),
  CHECK (kind = 'quota_reached' OR price_range IS NULL)
);
CREATE INDEX feedback_kind_created_idx ON public.feedback (kind, created_at);
CREATE INDEX feedback_asset_idx ON public.feedback (asset_id);

ALTER TABLE public.feedback ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.feedback FROM anon, authenticated;
GRANT INSERT ON public.feedback TO authenticated;

-- Insert as yourself, and rate only your own images. No SELECT policy: nothing reads back.
CREATE POLICY feedback_insert_own ON public.feedback
  FOR INSERT TO authenticated
  WITH CHECK (
    (SELECT auth.uid()) = user_id
    AND (asset_id IS NULL OR EXISTS (
      SELECT 1 FROM public.asset a
      WHERE a.id = asset_id AND a.user_id = (SELECT auth.uid())))
  );
