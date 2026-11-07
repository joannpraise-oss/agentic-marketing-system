import { createClient } from "https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2.49.1/+esm";
import { SUPABASE_PUBLISHABLE_KEY, SUPABASE_URL } from "../config.js";

// PKCE: the confirmation, Google and reset links come back with ?code=..., which supabase-js
// exchanges for a session on page load (detectSessionInUrl).
export const supabase = createClient(SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY, {
  auth: { flowType: "pkce", detectSessionInUrl: true, persistSession: true, autoRefreshToken: true },
});

export const callbackUrl = () => `${location.origin}/auth/callback`;

/** The signed-in user, or a redirect to /sign-in. Call at the top of every signed-in page. */
export async function requireUser() {
  const { data } = await supabase.auth.getSession();
  if (!data.session) {
    location.replace("/sign-in/");
    return new Promise(() => {}); // never resolves: the page is leaving
  }
  return data.session.user;
}

export async function signOut() {
  await supabase.auth.signOut(); // scope "global": ends the session on every device
  location.replace("/sign-in/");
}

export function continueWithGoogle() {
  return supabase.auth.signInWithOAuth({ provider: "google", options: { redirectTo: callbackUrl() } });
}
