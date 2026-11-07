import { TURNSTILE_SITE_KEY } from "../config.js";

// Pages load https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit (async).

function loaded() {
  return new Promise((resolve) => {
    const check = () => (window.turnstile ? resolve() : setTimeout(check, 50));
    check();
  });
}

/** Render the CAPTCHA into `container`; resolves to { token(), reset() }. A token is good for one request. */
export async function mountTurnstile(container) {
  await loaded();
  let token = "";
  const widget = window.turnstile.render(container, {
    sitekey: TURNSTILE_SITE_KEY,
    callback: (t) => { token = t; },
    "expired-callback": () => { token = ""; },
  });
  return {
    token: () => token,
    reset: () => { token = ""; window.turnstile.reset(widget); },
  };
}
