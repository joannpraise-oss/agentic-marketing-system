import { supabase } from "./supabase.js";

// Feedback goes straight to Supabase: RLS lets a user insert their own rows and read none, so
// never chain .select() on these inserts (asking for the row back would be refused).

const DOWN_REASONS = [
  ["label_wrong", "Label wrong"],
  ["not_real", "Doesn’t look real"],
  ["wrong_size", "Wrong product size"],
  ["off_brand", "Not on-brand"],
  ["other", "Other"],
];

const PRICE_RANGES = [
  ["under_10", "Under $10 a month"],
  ["10_25", "$10–25 a month"],
  ["25_50", "$25–50 a month"],
  ["50_100", "$50–100 a month"],
  ["over_100", "$100+ a month"],
  ["wouldnt_pay", "I wouldn’t pay"],
];

const SURVEY_SHOWN_KEY = "brkeven.quotaSurveyShown";

async function send(row) {
  const { data } = await supabase.auth.getSession();
  if (!data.session) return false;
  const { error } = await supabase.from("feedback").insert({ user_id: data.session.user.id, ...row });
  return !error;
}

function el(tag, props = {}, children = []) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

/** 👍/👎 for one draft. A tap saves at once; 👎 then offers reason chips, 👍 a "What worked?" note. */
export function ratingControls(assetId) {
  const up = el("button", { type: "button", textContent: "👍", ariaLabel: "Good image" });
  const down = el("button", { type: "button", textContent: "👎", ariaLabel: "Bad image" });
  const status = el("span", { className: "message" });
  const extra = el("div", { className: "chips" });
  const wrap = el("div", {}, [el("div", { className: "rate" }, [up, down, status]), extra]);

  const rate = async (rating, reason = null, message = null) => {
    up.setAttribute("aria-pressed", rating === 1);
    down.setAttribute("aria-pressed", rating === -1);
    // A changed vote is a new row; the latest one counts.
    const ok = await send({ kind: "image_rating", asset_id: assetId, rating, reason, message });
    status.textContent = ok ? "Thanks" : "Not saved";
  };

  up.onclick = async () => {
    await rate(1);
    const note = el("input", { type: "text", placeholder: "What worked? (optional)", maxLength: 2000 });
    const save = el("button", { type: "button", textContent: "Send" });
    save.onclick = async () => { if (note.value.trim()) await rate(1, null, note.value.trim()); extra.replaceChildren(); };
    extra.replaceChildren(note, save);
  };

  down.onclick = async () => {
    await rate(-1);
    const chips = DOWN_REASONS.map(([value, label]) => {
      const chip = el("button", { type: "button", textContent: label });
      chip.onclick = async () => {
        if (value !== "other") {
          await rate(-1, value);
          return extra.replaceChildren();
        }
        const text = el("input", { type: "text", placeholder: "What was wrong?", maxLength: 2000 });
        const save = el("button", { type: "button", textContent: "Send" });
        save.onclick = async () => { await rate(-1, "other", text.value.trim() || null); extra.replaceChildren(); };
        extra.replaceChildren(text, save);
      };
      return chip;
    });
    extra.replaceChildren(...chips);
  };
  return wrap;
}

function readFlag(key) {
  try { return localStorage.getItem(key) === "1"; } catch { return false; }
}

function writeFlag(key) {
  try { localStorage.setItem(key, "1"); } catch { /* private window: the survey may show again */ }
}

/** Shown once, when the API says free_quota_used with nothing left. Skippable. */
export function showQuotaSurvey() {
  if (readFlag(SURVEY_SHOWN_KEY)) return;
  writeFlag(SURVEY_SHOWN_KEY);
  const answer = el("textarea", { rows: 3, maxLength: 2000, id: "survey-answer" });
  const prices = PRICE_RANGES.map(([value, label]) =>
    el("label", {}, [el("input", { type: "radio", name: "price", value }), document.createTextNode(label)]));
  const skip = el("button", { type: "button", textContent: "Skip" });
  const submit = el("button", { type: "submit", textContent: "Send", className: "primary" });
  submit.style.width = "auto";
  submit.style.marginTop = "0";
  const dialog = el("dialog", {}, [
    el("form", { method: "dialog" }, [
      el("h2", { textContent: "You’ve used your free images" }),
      el("label", { htmlFor: "survey-answer", textContent: "What would make Brkeven worth paying for?" }),
      answer,
      el("p", { textContent: "What would you pay for it?" }),
      el("div", { className: "price-options" }, prices),
      el("div", { className: "dialog-actions" }, [skip, submit]),
    ]),
  ]);
  skip.onclick = () => dialog.close();
  dialog.querySelector("form").onsubmit = async () => {
    const price = dialog.querySelector("input[name=price]:checked")?.value ?? null;
    if (answer.value.trim() || price) {
      await send({ kind: "quota_reached", message: answer.value.trim() || null, price_range: price });
    }
  };
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}

/** The Feedback button for every signed-in page. `page` goes in reason as page:<name>. */
export function mountFeedbackButton(page) {
  const button = el("button", { type: "button", textContent: "Feedback", className: "feedback-button" });
  button.onclick = () => {
    const text = el("textarea", { rows: 4, maxLength: 2000, required: true, id: "feedback-text" });
    const status = el("p", { className: "message" });
    const cancel = el("button", { type: "button", textContent: "Cancel" });
    const submit = el("button", { type: "submit", textContent: "Send", className: "primary" });
    submit.style.width = "auto";
    submit.style.marginTop = "0";
    const form = el("form", {}, [
      el("label", { htmlFor: "feedback-text", textContent: "What’s on your mind?" }), text, status,
      el("div", { className: "dialog-actions" }, [cancel, submit]),
    ]);
    const dialog = el("dialog", {}, [form]);
    cancel.onclick = () => dialog.close();
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (!text.value.trim()) return;
      const ok = await send({ kind: "general", message: text.value.trim(), reason: `page:${page}`.slice(0, 50) });
      if (ok) return dialog.close();
      status.className = "message error";
      status.textContent = "Not sent. Please try again.";
    };
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog);
    dialog.showModal();
  };
  document.body.append(button);
}
