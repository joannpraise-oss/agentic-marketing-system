import { API_URL } from "../config.js";
import { signOut, supabase } from "./supabase.js";

/**
 * Call the Brkeven API as the signed-in user. Returns { ok, status, body }.
 * A 401 means the session is gone: sign out and go to /sign-in.
 */
export async function api(path, { method = "GET", json, form } = {}) {
  const { data } = await supabase.auth.getSession(); // refreshes the token if it's about to expire
  const headers = { Authorization: `Bearer ${data.session?.access_token ?? ""}` };
  let body;
  if (json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(json);
  } else if (form) {
    body = form; // the browser sets the multipart Content-Type
  }
  const resp = await fetch(`${API_URL}${path}`, { method, headers, body });
  const parsed = await resp.json().catch(() => ({}));
  if (resp.status === 401) {
    await signOut();
  }
  return { ok: resp.ok, status: resp.status, body: parsed };
}
