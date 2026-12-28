// Mise pantry web app. Plain JS, no build step.

const $ = (sel, el = document) => el.querySelector(sel);
const view = $("#view");
const state = {
  tab: "pantry",
  token: load("mise.token"),
  me: null,
  listId: load("mise.list"),
  recipe: null,
};

function load(k) { try { return localStorage.getItem(k); } catch { return null; } }
function save(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch {} }

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}`, ...(opts.headers || {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 401) { signOut(); throw new Error("Please sign in again"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Something went wrong (${res.status})`);
  return data;
}

// ---- toast with undo ---------------------------------------------------

let toastTimer;
let toastAction = null;
// A toast, with Undo for an undoable event, or one other button: action = { label, run }.
function toast(text, event, action) {
  const t = $("#toast");
  toastAction = action || null;
  t.innerHTML = `<span class="grow">${esc(text)}</span>${event?.can_undo ? `<button data-undo="${event.id}">Undo</button>` : ""}` +
    (action ? `<button data-action>${esc(action.label)}</button>` : "");
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 6000);
}
$("#toast").addEventListener("click", async (e) => {
  if (e.target.dataset.action !== undefined && toastAction) {
    const run = toastAction.run;
    toastAction = null;
    $("#toast").hidden = true;
    return run();
  }
  const id = e.target.dataset.undo;
  if (!id) return;
  $("#toast").hidden = true;
  await undo(id);
});

async function undo(id) {
  try {
    const { event } = await api(`/api/activity/${id}/undo`, { method: "POST" });
    toast(event.summary);
    render();
  } catch (err) { toast(err.message); }
}

// ---- sheet -------------------------------------------------------------

// Runs once when the current sheet closes (the food sheet uses it to refresh the pantry list).
let onSheetClose = null;
function openSheet(html, onMount) {
  const sheet = $("#sheet");
  onSheetClose = null;
  $(".sheet-body", sheet).innerHTML =
    `<button type="button" class="sheet-x" data-close aria-label="Close">${CLEAR}</button>` + html;
  sheet.hidden = false;
  onMount?.($(".sheet-body", sheet));
}
function closeSheet() {
  $("#sheet").hidden = true;
  const after = onSheetClose;
  onSheetClose = null;
  after?.();
}
// Show what changed in a food's sheet, keeping the search as typed.
const refreshPantry = () => { if (state.tab === "pantry") loadFoods($("#q")?.value.trim() || ""); };
$("#sheet").addEventListener("click", (e) => { if (e.target.dataset.close !== undefined) closeSheet(); });

// ---- sign in -----------------------------------------------------------

function signOut() {
  state.token = null; state.me = null; save("mise.token", null);
  render();
}

function renderSignIn() {
  $("#tabs").hidden = true;
  $("#who").hidden = true;
  $("#title").textContent = "Mise";
  view.innerHTML = `
    <form class="signin card" style="padding:20px" id="signin">
      <h2 style="margin-top:0">Sign in with Mealie</h2>
      <p>In Mealie, open your profile, then <b>API Tokens</b>, create a token named “Mise” and paste it here.
         Each of you uses your own, so the activity feed knows who changed what.</p>
      <!-- Password managers pair a saved password with a username; give them a fixed one. -->
      <input class="sr-only" type="text" name="username" autocomplete="username" value="Mealie API token"
             readonly tabindex="-1" aria-hidden="true">
      <label for="tok">Mealie API token</label>
      <div class="secret">
        <input id="tok" name="password" type="password" autocomplete="current-password"
               autocapitalize="off" autocorrect="off" spellcheck="false" required>
        <button type="button" class="reveal" id="tok-reveal" aria-controls="tok" aria-pressed="false"
                aria-label="Show token">Show</button>
      </div>
      <div class="row-actions"><button type="submit">Sign in</button></div>
      <p id="err" class="muted"></p>
    </form>`;
  $("#tok-reveal").addEventListener("click", (e) => {
    const input = $("#tok"), shown = input.type === "password";
    input.type = shown ? "text" : "password";
    e.currentTarget.textContent = shown ? "Hide" : "Show";
    e.currentTarget.setAttribute("aria-pressed", String(shown));
    e.currentTarget.setAttribute("aria-label", shown ? "Hide token" : "Show token");
  });
  $("#signin").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#tok").type = "password"; // managers only offer to save from a password field
    state.token = $("#tok").value.trim();
    try {
      state.me = await api("/api/me");
      save("mise.token", state.token);
      render();
    } catch (err) {
      state.token = null;
      $("#err").textContent = err.message;
    }
  });
}

// ---- pantry ------------------------------------------------------------

let searchTimer;
async function renderPantry(q = "") {
  $("#title").textContent = "Pantry";
  view.innerHTML = `
    <div id="banners"></div>
    <div class="search"><div class="search-field"><input id="q" type="search" placeholder="Search or add a food" value="${esc(q)}">
      <button type="button" class="clear-q" id="clearQ" aria-label="Clear search"${q ? "" : " hidden"}>${CLEAR}</button></div>
      <button class="ghost scan-btn" id="scan" aria-label="Scan a barcode">${CAMERA} Scan</button></div>
    <div id="foods"><p class="empty">Loading…</p></div>`;
  $("#scan").addEventListener("click", () => openScanner("add"));
  const input = $("#q");
  const clear = $("#clearQ");
  input.addEventListener("input", () => {
    clear.hidden = !input.value;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadFoods(input.value.trim()), 250);
  });
  // Clearing keeps the keyboard up if it was already up, but doesn't pop it open
  // when you were just scrolling the list.
  let hadFocus = false;
  clear.addEventListener("pointerdown", () => { hadFocus = document.activeElement === input; });
  clear.addEventListener("click", () => {
    const refocus = hadFocus || document.activeElement === clear && !matchMedia("(pointer: coarse)").matches;
    clearSearch(input, clear);
    if (refocus) input.focus();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && input.value) { e.preventDefault(); clearSearch(input, clear); }
  });
  loadBanners();
  await loadFoods(q);
}

function clearSearch(input, clear) {
  input.value = "";
  clear.hidden = true;
  clearTimeout(searchTimer);
  loadFoods("");
}

// "Taken out for …" after I Made This, and the put-away tray.
async function loadBanners() {
  const box = $("#banners");
  if (!box) return;
  try {
    const [{ cooked }, { items }, { problems }] = await Promise.all([
      api("/api/cooked/recent"), api("/api/put-away"), api("/api/unit-problems"),
    ]);
    const html = [];
    for (const p of problems) {
      const units = p.units.map((u) => `“${esc(u)}”`).join(", ");
      html.push(`<div class="banner card alert"><div class="grow"><b>⚠ ${esc(p.food_name)}: can't convert ${units}</b>
        <div class="sub">${p.items} shopping list item${p.items === 1 ? "" : "s"} left as Mealie added ${p.items === 1 ? "it" : "them"}, so the amount may be wrong. ${esc(p.reasons.map((r) => r[0].toUpperCase() + r.slice(1)).join(". "))}.</div></div>
        <button class="small" data-fix="${esc(p.food_id)}">Fix units</button></div>`);
    }
    if (items.length) {
      const n = items.length;
      html.push(`<div class="banner card"><div class="grow"><b>${n} item${n === 1 ? "" : "s"} to put away</b>
        <div class="sub">From the shopping list. Unconfirmed items go in on their own after a day.</div></div>
        <button class="small" id="review">Review</button></div>`);
    }
    for (const c of cooked) {
      html.push(`<div class="banner card"><div class="grow"><b>Taken out for ${esc(c.recipe_name)}</b>
        <div class="sub">${esc(c.detail)} · ${esc(c.user)} · ${ago(c.ts)}</div></div>
        <button class="ghost small" data-undo="${c.event_id}">Undo</button></div>`);
    }
    box.innerHTML = html.join("");
    $("#review", box)?.addEventListener("click", () => openPutAway(items));
    box.querySelectorAll("[data-undo]").forEach((b) => b.addEventListener("click", () => undo(b.dataset.undo)));
    box.querySelectorAll("[data-fix]").forEach((b) => b.addEventListener("click", () => openFood(b.dataset.fix)));
  } catch { box.innerHTML = ""; }
}

// The put-away sheet keeps what you've typed while you go off to scan something.
let putAway = null;

function openPutAway(items) {
  putAway = { items, values: {}, skips: {}, scanned: {} };
  showPutAway();
}

function savePutAwayInputs(el) {
  el.querySelectorAll("[data-item]").forEach((li) => {
    const amt = $(".amt", li);
    if (amt) putAway.values[li.dataset.item] = amt.value;
    putAway.skips[li.dataset.item] = $(".skipbox", li).checked;
  });
}

function showPutAway() {
  const { items, values, skips, scanned } = putAway;
  openSheet(`
    <h2>Put away</h2>
    <p class="muted">Scan what you bought, or fix any amount that's wrong, then tap Done.
      A blank amount uses the suggestion.</p>
    <button class="ghost scan-btn" id="paScan">${CAMERA} Scan a barcode</button>
    <ul class="list card">${items.map((it) => `
      <li data-item="${esc(it.item_id)}" data-food="${esc(it.food_id || "")}"><div class="grow">
        <div class="name">${esc(it.food_name || it.display)}</div>
        ${it.tracking === "quantity"
          ? `<input class="amt" placeholder="${esc(it.suggested_text || "how much?")}" value="${esc(values[it.item_id] || "")}" ${it.needs_amount ? "required" : ""}>`
          : `<div class="sub">Mark as on hand</div>`}
        ${scanned[it.item_id] ? `<div class="sub ok">Scanned: ${esc(scanned[it.item_id].join(", "))}</div>` : ""}
      </div>
      <label class="skip"><input type="checkbox" class="skipbox" ${skips[it.item_id] ? "checked" : ""}> Skip</label></li>`).join("")}
    </ul>
    <div class="row-actions"><button id="putDone">Done</button></div>`, (el) => {
    $("#paScan", el).addEventListener("click", () => {
      savePutAwayInputs(el);
      openScanner("putaway");
    });
    $("#putDone", el).addEventListener("click", async () => {
      const choices = [...el.querySelectorAll("[data-item]")].map((li) => ({
        item_id: li.dataset.item,
        amount_text: $(".amt", li)?.value.trim() || null,
        skip: $(".skipbox", li).checked,
      }));
      try {
        const { event } = await api("/api/put-away", { method: "POST", body: { items: choices } });
        closeSheet();
        putAway = null;
        if (event) toast(event.summary, event);
        render();
      } catch (err) { toast(err.message); }
    });
  });
}

// A scan made from the put-away sheet fills in the matching item instead of adding stock.
async function scannedForPutAway(b, count) {
  const it = putAway.items.find((i) => i.food_id === b.food_id && !putAway.scanned[i.item_id]) ||
    putAway.items.find((i) => i.food_id === b.food_id);
  const label = `${count > 1 ? `${count} × ` : ""}${b.product_name || b.food_name}`;
  if (!it) {
    // Bought but not on the list: put it straight in.
    try {
      const res = await api(`/api/barcodes/${b.code}`, { method: "POST", body: { food_id: b.food_id, count } });
      showPutAway();
      toast(`Not on the list, so added now. ${res.event.summary}`, res.event);
    } catch (err) { showPutAway(); toast(err.message); }
    return;
  }
  (putAway.scanned[it.item_id] ||= []).push(label);
  if (it.tracking === "quantity" && b.amount) {
    const sums = (putAway.sums ||= {});
    sums[it.item_id] = (sums[it.item_id] || 0) + b.amount * count;
    putAway.values[it.item_id] = amountText(sums[it.item_id], b.base_unit);
  }
  putAway.skips[it.item_id] = false;
  showPutAway();
}

function amountText(value, unit) {
  const v = Math.round(value * 100) / 100;
  return `${v} ${unit}`;  // "piece", "g" or "ml": a bare number would mean the food's count unit
}

// ---- barcode scanning ------------------------------------------------------
//
// Live camera when the browser allows it (HTTPS or localhost), otherwise the phone's
// camera app through a photo, which works over plain http too. Photos are shrunk on
// the phone and read by Mise.

const CAMERA = `<span aria-hidden="true">📷</span>`;
const FLIP = `<svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><path d="M9 13a3 3 0 0 1 5-2.2M15 13a3 3 0 0 1-5 2.2"/><path d="M14 8.8v2h-2M10 17.2v-2h2"/></svg>`;
const CLEAR = `<svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>`;
// A list, not a cart: these put a food on the Mealie shopping list. Carts mean Kroger's (the Shop tab).
const LIST_ADD = `<svg aria-hidden="true" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><g stroke-width="1.7"><rect x="2.4" y="2" width="4.2" height="4.2" rx="1"/><rect x="2.4" y="9.9" width="4.2" height="4.2" rx="1"/><rect x="2.4" y="17.8" width="4.2" height="4.2" rx="1"/></g><path d="M10.5 4.1h10.5M10.5 12h3.6"/><path d="M17.8 13.2v8M13.8 17.2h8" stroke-width="2.2"/></svg>`;
const LIST_ON = `<svg aria-hidden="true" viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><g stroke-width="1.7"><rect x="2.4" y="2" width="4.2" height="4.2" rx="1"/><rect x="2.4" y="9.9" width="4.2" height="4.2" rx="1"/><rect x="2.4" y="17.8" width="4.2" height="4.2" rx="1"/></g><path d="M10.5 4.1h10.5M10.5 12h3.6"/><path d="M13.6 17.6l3 3 5-6.2" stroke-width="2.4"/></svg>`;
const listBtn = (attrs, label, listed) => {
  const title = listed ? `On the shopping list: ${listed.join(", ")}` : label;
  return `<button class="icon to-list${listed ? " on" : ""}" ${attrs} data-label="${esc(label)}" aria-label="${esc(title)}" title="${esc(title)}">${listed ? LIST_ON : LIST_ADD}</button>`;
};

// What's on the Mealie shopping lists now, so its list button shows green with a check: { foods: {id: [text]}, notes: [text] }.
const onList = { foods: {}, notes: [] };
let onListAt = 0;
async function loadOnList() {
  if (Date.now() - onListAt < 15000) return;  // typing a search shouldn't ask Mealie on every pause
  try { Object.assign(onList, await api("/api/shopping-list")); onListAt = Date.now(); } catch { /* the buttons just stay plain */ }
}
const listedFood = (id) => onList.foods[id]?.length ? onList.foods[id] : null;
const listedText = (text) => {
  const t = String(text).trim().toLowerCase();
  return onList.notes.some((n) => n.toLowerCase() === t) ? [text] : null;
};
let liveStop = null;

function openScanner(mode) {
  const live = window.isSecureContext && navigator.mediaDevices?.getUserMedia;
  openSheet(`
    <h2>Scan a barcode</h2>
    ${live ? `<div class="camera"><video id="cam" playsinline muted></video><div class="aim"></div></div>
      <div class="cam-row"><p class="muted" id="camMsg">Point the camera at the barcode.</p>
        <button type="button" class="ghost small" id="flip" hidden>${FLIP} Switch camera</button></div>` : ""}
    <label class="btn photo-btn">${CAMERA} ${live ? "Or take a photo" : "Take a photo of the barcode"}
      <input type="file" id="shot" accept="image/*" capture="environment" hidden></label>
    <p class="muted" id="shotMsg">${live ? "" : "Fill the photo with the barcode and keep it sharp."}</p>
    <label for="typed">Or type the number under the barcode</label>
    <form id="typedForm" class="inline-form">
      <input id="typed" inputmode="numeric" autocomplete="off" placeholder="e.g. 5000112548167">
      <button type="submit">Look up</button>
    </form>
    <div class="row-actions"><button class="ghost" id="scanCancel">Cancel</button></div>`, (el) => {
    const done = (code) => { stopLive(); lookupCode(code, mode); };
    $("#scanCancel", el).addEventListener("click", () => { stopLive(); mode === "putaway" ? showPutAway() : closeSheet(); });
    $("#typedForm", el).addEventListener("submit", (e) => {
      e.preventDefault();
      const code = $("#typed", el).value.replace(/\D/g, "");
      if (code) done(code);
    });
    $("#shot", el).addEventListener("change", async (e) => {
      const file = e.target.files?.[0];
      if (!file) return;
      const msg = $("#shotMsg", el);
      msg.textContent = "Reading the barcode…";
      try {
        const codes = await decodeBlob(await shrink(file));
        if (codes.length) return done(codes[0]);
        msg.textContent = "Couldn't find a barcode in that photo. Try closer, with the barcode filling the frame and in focus.";
      } catch (err) { msg.textContent = err.message; }
      e.target.value = "";
    });
    if (live) startLive(el, done);
  });
}

// Close the camera when the sheet closes any other way.
$("#sheet").addEventListener("click", (e) => { if (e.target.dataset.close !== undefined) stopLive(); });

function stopLive() { liveStop?.(); liveStop = null; }

async function startLive(el, done) {
  const video = $("#cam", el);
  const msg = $("#camMsg", el);
  let stream, timer, stopped = false, busy = false;
  liveStop = () => { stopped = true; clearTimeout(timer); stream?.getTracks().forEach((t) => t.stop()); };
  // Front or back, as picked last time on this device; the back camera by default.
  // Facing rather than a device id: phones list several back lenses (ultra-wide can't
  // focus up close), and some in-app browsers (Fully Kiosk) list cameras without ids.
  let facing = load("mise.facing") === "user" ? "user" : "environment";
  const open = async (want) => {
    const tries = [{ facingMode: { exact: want } }, { facingMode: want }];
    let last;
    for (const v of tries) {
      try { return await navigator.mediaDevices.getUserMedia({ video: { ...v, width: { ideal: 1920 } }, audio: false }); }
      catch (err) { last = err; }
    }
    throw last;
  };
  const show = async (s) => {
    stream = s;
    video.classList.toggle("mirror", (s.getVideoTracks()[0]?.getSettings().facingMode || facing) === "user");
    video.srcObject = s;
    await video.play().catch(() => {});
  };
  try {
    const s = await open(facing);
    if (stopped) return s.getTracks().forEach((t) => t.stop());
    await show(s);
  } catch {
    msg.textContent = "Mise can't use the camera here. Take a photo instead.";
    $(".camera", el)?.remove();
    return;
  }
  // Offer a switch on phones and tablets (they nearly all have a front and a back
  // camera), and anywhere the browser lists more than one. iPhone home-screen apps and
  // Fully Kiosk can hide the camera list, so the list alone isn't enough. A device that
  // turns out to have one camera stops offering it.
  const flip = $("#flip", el);
  const offer = () => { if (!stopped && load("mise.oneCamera") !== "1") flip.hidden = false; };
  if (navigator.maxTouchPoints > 0) offer();
  const listCams = () => Promise.race([
    navigator.mediaDevices.enumerateDevices().catch(() => []),
    new Promise((r) => setTimeout(() => r([]), 1500)),
  ]).then((ds) => ds.filter((d) => d.kind === "videoinput"));
  listCams().then((cams) => { if (cams.length > 1) offer(); });

  const openOther = async (want) => {
    const was = stream?.getVideoTracks()[0]?.getSettings().deviceId;
    // Most phones and tablets can't run two cameras at once: let go of this one first.
    stream?.getTracks().forEach((t) => t.stop());
    try {
      return await navigator.mediaDevices.getUserMedia({ video: { facingMode: { exact: want }, width: { ideal: 1920 } }, audio: false });
    } catch (err) {
      // Some browsers don't say which way a camera faces: try any other camera instead.
      const other = (await listCams()).find((d) => d.deviceId && d.deviceId !== was);
      if (!other) throw err;
      return navigator.mediaDevices.getUserMedia({ video: { deviceId: { exact: other.deviceId }, width: { ideal: 1920 } }, audio: false });
    }
  };
  flip.addEventListener("click", async () => {
    const want = facing === "user" ? "environment" : "user";
    flip.disabled = true;
    try {
      const s = await openOther(want);
      if (stopped) return s.getTracks().forEach((t) => t.stop());
      facing = want;
      save("mise.facing", facing);
      await show(s);
      msg.textContent = "Point the camera at the barcode.";
    } catch (err) {
      const none = err?.name === "OverconstrainedError" || err?.name === "NotFoundError";
      if (none) { save("mise.oneCamera", "1"); flip.hidden = true; }
      msg.textContent = none ? "This device only has one camera." : `Couldn't switch cameras (${err?.name || "unknown error"}).`;
      try { await show(await open(facing)); } catch { msg.textContent = "Mise can't use the camera here. Take a photo instead."; }
    }
    flip.disabled = false;
  });
  const detector = "BarcodeDetector" in window
    ? new window.BarcodeDetector({ formats: ["ean_13", "ean_8", "upc_a", "upc_e"] })
    : null;
  const canvas = document.createElement("canvas");
  const tick = async () => {
    if (stopped) return;
    if (!busy && video.videoWidth) {
      busy = true;
      try {
        let code = null;
        if (detector) {
          const found = await detector.detect(video);
          code = found[0]?.rawValue;
        } else {
          // No built-in reader (iPhone): send a frame to Mise to read.
          const scale = Math.min(1, 1280 / video.videoWidth);
          canvas.width = video.videoWidth * scale;
          canvas.height = video.videoHeight * scale;
          canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
          const blob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", 0.85));
          code = (await decodeBlob(blob))[0];
        }
        if (code && !stopped) { navigator.vibrate?.(60); return done(code); }
      } catch { /* keep looking */ }
      busy = false;
    }
    timer = setTimeout(tick, detector ? 150 : 600);
  };
  tick();
}

// Phone photos are several MB; a 1600 px JPEG reads just as well and uploads fast.
async function shrink(file) {
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    const c = document.createElement("canvas");
    c.width = Math.round(bmp.width * scale);
    c.height = Math.round(bmp.height * scale);
    c.getContext("2d").drawImage(bmp, 0, 0, c.width, c.height);
    return await new Promise((r) => c.toBlob(r, "image/jpeg", 0.9));
  } catch { return file; }
}

async function decodeBlob(blob) {
  const res = await fetch("/api/barcodes/decode", {
    method: "POST",
    headers: { "Content-Type": blob.type || "image/jpeg", Authorization: `Bearer ${state.token}` },
    body: blob,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Something went wrong (${res.status})`);
  return data.codes;
}

async function lookupCode(code, mode) {
  openSheet(`<h2>Looking up ${esc(code)}…</h2><p class="muted">Checking Open Food Facts.</p>`);
  let b;
  try { b = await api(`/api/barcodes/${encodeURIComponent(code)}`); } catch (err) {
    toast(err.message);
    return mode === "putaway" ? showPutAway() : closeSheet();
  }
  if (b.matched && mode === "putaway") return scannedForPutAway(b, 1);
  if (b.matched) return addScanned(b, 1);
  openMatch(b, mode);
}

async function addScanned(b, count, packageText) {
  try {
    const res = await api(`/api/barcodes/${b.code}`, {
      method: "POST", body: { food_id: b.food_id, count, package_text: packageText ?? b.package_text },
    });
    toast(res.event.summary, res.event);
    refreshPantry();
    // A food Mise hasn't set up yet: go straight to its settings instead of making you search for it.
    if (res.new_food) openFood(b.food_id, { fresh: true });
    else closeSheet();
  } catch (err) { toast(err.message); }
}

// First time Mise sees a product: which food is it, and how much is in one?
function openMatch(b, mode) {
  const title = [b.brand, b.product_name].filter(Boolean).join(" ") || `Barcode ${b.code}`;
  const known = b.found
    ? `${b.quantity_text ? `${esc(b.quantity_text)} · ` : ""}from Open Food Facts`
    : b.off_error ? esc(b.off_error) : "Open Food Facts doesn't know this one yet.";
  let chosen = b.suggestions[0] || null;
  const pick = (f) => `<button type="button" class="pick ${chosen?.id === f.id ? "on" : ""}" data-id="${esc(f.id)}" data-name="${esc(f.name)}">${esc(f.name)}</button>`;
  openSheet(`
    <h2>${esc(title)}</h2>
    <p class="muted">${known}</p>
    <p class="intro"><b>New barcode.</b> Link it to a food and its package size once, and next time it goes straight in.</p>
    <label for="foodQ">Which food is it?</label>
    <div class="picks" id="picks">${b.suggestions.map(pick).join("")}</div>
    <input id="foodQ" type="search" placeholder="Search your Mealie foods, or type a new one" autocomplete="off">
    <div class="picks" id="found"></div>
    <p class="chosen" id="chosen"></p>
    <div class="grid2">
      <div><label for="pkg">Package size</label>
        <input id="pkg" value="${esc(b.package_text)}" placeholder="e.g. 1 box, 4 sticks, 500 g"></div>
      ${mode === "putaway" ? "" : `<div><label for="count">How many did you buy?</label>
        <input id="count" type="number" min="1" max="99" value="1" inputmode="numeric"></div>`}
    </div>
    <div class="row-actions">
      <button class="ghost" id="matchCancel">Cancel</button>
      <button id="matchOk">${mode === "putaway" ? "Use it" : "Add to stock"}</button>
    </div>`, (el) => {
    const choose = (btn) => {
      chosen = { id: btn.dataset.id, name: btn.dataset.name };
      el.querySelectorAll(".pick").forEach((p) => p.classList.toggle("on", p.dataset.id === chosen.id));
      showChosen();
    };
    el.addEventListener("click", (e) => { const p = e.target.closest(".pick"); if (p) choose(p); });
    const showChosen = () => {
      $("#chosen", el).innerHTML = chosen ? `This is <b>${esc(chosen.name)}</b>` : "Pick a food above, or create one.";
    };
    showChosen();
    let t;
    $("#foodQ", el).addEventListener("input", (e) => {
      clearTimeout(t);
      const q = e.target.value.trim();
      // Typing means the guess was wrong: don't quietly keep it.
      if (q && chosen) { chosen = null; el.querySelectorAll(".pick").forEach((p) => p.classList.remove("on")); showChosen(); }
      t = setTimeout(async () => {
        if (!q) return ($("#found", el).innerHTML = "");
        try {
          const { foods } = await api(`/api/pantry?q=${encodeURIComponent(q)}`);
          const exact = foods.find((f) => sameName(f.food_name, q));
          if (exact && !chosen) { chosen = { id: exact.food_id, name: exact.food_name }; showChosen(); }
          $("#found", el).innerHTML = foods.slice(0, 12).map((f) => pick({ id: f.food_id, name: f.food_name })).join("") +
            (exact ? "" : `${foods.length ? "" : `<span class="muted">Mealie has no food called “${esc(q)}”.</span>`}
              <button type="button" class="ghost small" id="createFood">+ Create “${esc(q)}”</button>`);
          $("#createFood", el)?.addEventListener("click", async () => {
            try {
              const f = await createFood(q);
              chosen = { id: f.food_id, name: f.food_name };
              $("#found", el).innerHTML = pick(chosen);
              showChosen();
            } catch (err) { toast(err.message); }
          });
        } catch (err) { $("#found", el).textContent = err.message; }
      }, 250);
    });
    $("#matchCancel", el).addEventListener("click", () => (mode === "putaway" ? showPutAway() : closeSheet()));
    $("#matchOk", el).addEventListener("click", async () => {
      if (!chosen) {
        const typed = $("#foodQ", el).value.trim();
        return toast(typed ? `Tap Create “${typed}”, or pick a food` : "Pick which food this is first");
      }
      const packageText = $("#pkg", el).value.trim();
      const count = Math.max(1, parseInt($("#count", el)?.value || "1", 10) || 1);
      if (mode !== "putaway") return addScanned({ ...b, food_id: chosen.id }, count, packageText);
      try {
        const res = await api(`/api/barcodes/${b.code}`, {
          method: "POST", body: { food_id: chosen.id, package_text: packageText, add: false },
        });
        scannedForPutAway(res.barcode, 1);
      } catch (err) { toast(err.message); }
    });
  });
}

const sameName = (a, b) => (a || "").trim().replace(/\s+/g, " ").toLowerCase() === (b || "").trim().replace(/\s+/g, " ").toLowerCase();

// A new Mealie food (or the one already called that). Returns { food_id, food_name, created }.
async function createFood(name, addToPantry = false) {
  const f = await api("/api/foods", { method: "POST", body: { name, add_to_pantry: addToPantry } });
  toast(f.created ? `Created ${f.food_name} in Mealie` : `Mealie already has ${f.food_name}`);
  return f;
}

function createRow(q) {
  return `<div class="create card"><div class="grow"><b>Create “${esc(q)}”</b>
    <div class="sub">Adds it to Mealie's foods and your pantry.</div></div>
    <button class="small" id="createFood">Create</button></div>`;
}

async function loadFoods(q) {
  const box = $("#foods");
  if (!box) return;
  try {
    const [{ foods, types }] = await Promise.all([api(`/api/pantry${q ? `?q=${encodeURIComponent(q)}` : ""}`), loadOnList()]);
    const offerCreate = q && !foods.some((f) => sameName(f.food_name, q));
    if (!foods.length && !q) {
      box.innerHTML = `<p class="empty">Nothing tracked yet. Search for a food above to start, such as eggs or flour.</p>`;
      return;
    }
    box.innerHTML = (foods.length ? groupsHtml(foods, types, q) : `<p class="empty">Mealie has no food called “${esc(q)}”.</p>`) +
      (offerCreate ? createRow(q) : "");
    $("#createFood", box)?.addEventListener("click", async () => {
      try {
        const f = await createFood(q, true);
        $("#q").value = "";
        await loadFoods("");
        openFood(f.food_id);
      } catch (err) { toast(err.message); }
    });
    box.querySelectorAll("details[data-group]").forEach((d) =>
      d.addEventListener("toggle", () => { if (!q) setClosed(d.dataset.group, !d.open); }),
    );
    $("#foldall", box)?.addEventListener("click", () => {
      const groups = [...box.querySelectorAll("details[data-group]")];
      const close = groups.some((d) => d.open);
      groups.forEach((d) => { d.open = !close; setClosed(d.dataset.group, close); });
      $("#foldall", box).textContent = close ? "Open all" : "Close all";
    });
    box.querySelectorAll("[data-food]").forEach((el) =>
      el.addEventListener("click", () => openFood(el.dataset.food)),
    );
    box.querySelectorAll("[data-step]").forEach((el) =>
      el.addEventListener("click", async (e) => {
        e.stopPropagation();
        const [id, dir] = el.dataset.step.split(":");
        await change(id, dir === "+" ? "add" : "use", { amount_text: "1" });  // one of what it's counted in
        loadFoods($("#q")?.value.trim() || "");
      }),
    );
    box.querySelectorAll("[data-unstock]").forEach((el) =>
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        const f = foods.find((x) => x.food_id === el.dataset.unstock);
        setKeepStocked(el.dataset.unstock, f?.food_name || "This food", false);
      }),
    );
    box.querySelectorAll("[data-list-food]").forEach((el) =>
      el.addEventListener("click", (e) => { e.stopPropagation(); listFood(el.dataset.listFood, el); }),
    );
    box.querySelectorAll("[data-toggle]").forEach((el) =>
      el.addEventListener("click", async (e) => {
        e.stopPropagation();
        const [id, have] = el.dataset.toggle.split(":");
        await change(id, have === "1" ? "use" : "add", {});
        loadFoods($("#q")?.value.trim() || "");
      }),
    );
  } catch (err) { box.innerHTML = `<p class="empty">${esc(err.message)}</p>`; }
}

// Which pantry sections are closed, remembered on this phone. Search opens them all.
const LOW_OUT = "__low_out";
function closedGroups() { try { return new Set(JSON.parse(load("mise.closed") || "[]")); } catch { return new Set(); } }
function setClosed(group, closed) {
  const set = closedGroups();
  closed ? set.add(group) : set.delete(group);
  save("mise.closed", JSON.stringify([...set]));
}

function groupsHtml(foods, types, q) {
  const closed = q ? new Set() : closedGroups();
  const section = (key, title, list, cls = "") => `
    <details class="group ${cls}" data-group="${esc(key)}" ${closed.has(key) ? "" : "open"}>
      <summary><span class="gname">${esc(title)}</span><span class="count">${list.length}</span></summary>
      <ul class="list card">${list.map((f) => foodRow(f, key === LOW_OUT)).join("")}</ul>
    </details>`;
  const html = [];
  // Low / Out stays pinned on top; those foods also stay in their own section.
  // Foods wanted only when a recipe needs them never show here.
  const urgent = q ? [] : foods.filter((f) => f.keep_stocked !== false && (f.status === "low" || f.status === "out"))
    .sort((a, b) => (a.status === b.status ? 0 : a.status === "out" ? -1 : 1));
  if (urgent.length) html.push(section(LOW_OUT, "Low / Out", urgent, "urgent"));
  const byType = {};
  foods.forEach((f) => (byType[f.food_type] ||= []).push(f));
  const order = [...types, ...Object.keys(byType).filter((t) => !types.includes(t))];
  const sections = order.filter((t) => byType[t]?.length);
  if (!q && sections.length > 1) {
    const anyOpen = sections.some((t) => !closed.has(t)) || (urgent.length && !closed.has(LOW_OUT));
    html.push(`<div class="list-tools"><span class="muted">${foods.length} food${foods.length === 1 ? "" : "s"}</span>
      <button class="link" id="foldall">${anyOpen ? "Close all" : "Open all"}</button></div>`);
  }
  sections.forEach((t) => html.push(section(t, t, byType[t])));
  return html.join("");
}

// A food that's low or out but only wanted when a recipe needs it: shown quietly, not in red.
const idle = (f) => f.keep_stocked === false && (f.status === "low" || f.status === "out");

function foodRow(f, urgent = false) {
  const sub = idle(f) ? "don’t restock" : f.status === "low" ? "running low" :
    f.tracking === "quantity" && f.package_label ? `buy by the ${esc(f.package_label)}` :
    f.source === "mealie" ? "from Mealie’s on-hand" : "";
  let right;
  const qcls = idle(f) ? "qty idle" : f.status === "low" ? "qty low" : f.status === "out" ? "qty out" : "qty";
  if (f.tracking === "quantity" && f.stepper) {
    right = `<div class="stepper"><button class="icon" data-step="${f.food_id}:-" aria-label="One less">−</button>
      <span class="${qcls}">${esc(f.display)}</span>
      <button class="icon" data-step="${f.food_id}:+" aria-label="One more">+</button></div>`;
  } else if (f.tracking === "quantity") {
    right = `<span class="${qcls}">${esc(f.display)}</span>`;
  } else if (f.tracking === "presence") {
    right = `<button class="pill ${f.have ? "have" : idle(f) ? "idle" : "out"}" data-toggle="${f.food_id}:${f.have ? 1 : 0}">${f.have ? "Have" : "Out"}</button>`;
  } else {
    right = `<span class="pill staple">Staple</span>`;
  }
  const skip = urgent ? `<button class="icon unstock" data-unstock="${f.food_id}" aria-label="Don’t restock ${esc(f.food_name)}"
    title="Don’t restock">${UNSTOCK}</button>` : "";
  return `<li><button class="row" data-food="${f.food_id}"><div class="name">${esc(f.food_name)}</div>
    ${sub ? `<div class="sub">${sub}</div>` : ""}</button>${right}${skip}${listBtn(`data-list-food="${f.food_id}"`, listLabel(f), listedFood(f.food_id))}</li>`;
}

// Bell with a line through it: stop nagging about this food.
const UNSTOCK = `<svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8.6 3.6A6 6 0 0 1 18 8.5c0 3.4.8 5.6 1.6 7M6.2 6.6C6.1 7.2 6 7.8 6 8.5c0 4.8-1.8 7.5-2.5 8.5H17"/><path d="M10.3 20.5a2 2 0 0 0 3.4 0"/><path d="M3 3l18 18"/></svg>`;

// "Restock" or "Don't restock" (only when a recipe needs it), with a way back.
async function setKeepStocked(foodId, name, keep, { undoable = true } = {}) {
  try {
    await api(`/api/foods/${foodId}/keep-stocked`, { method: "PUT", body: { keep_stocked: keep } });
    toast(keep ? `${name}: restock` : `${name}: don’t restock. It won’t show in Low / Out.`, null,
      undoable ? { label: "Undo", run: () => setKeepStocked(foodId, name, !keep, { undoable: false }) } : null);
    if (state.tab === "pantry") loadFoods($("#q")?.value.trim() || "");
    return true;
  } catch (err) { toast(err.message); return false; }
}

// "Add 1 dozen to shopping list": what the pantry's list button puts on.
function listLabel(f) {
  const size = f.tracking === "quantity" && f.package_label;
  return size ? `Add 1 ${/^\d/.test(size) ? "× " : ""}${size} to shopping list` : "Add to shopping list";
}
const listFood = (foodId, btn) => listTap(btn, () => toList(`/api/foods/${foodId}/shopping-list`, {}, btn, foodId));

// A green button says what's already on the list and offers to add more; a plain one adds.
function listTap(btn, add) {
  const listed = btn?.classList.contains("on") && (listedFood(btn.dataset.listFood) || listedText(btn.dataset.listText || ""));
  if (!listed) return add();
  toast(`Already on the shopping list: ${listed.join(", ")}`, null, { label: "Add more", run: add });
}

async function change(foodId, action, body) {
  try {
    const res = await api(`/api/foods/${foodId}/${action}`, { method: "POST", body });
    toast(res.event.summary, res.event);
    return res;
  } catch (err) { toast(err.message); }
}

// Earliest use-by date among what's on hand, as "Dec 2".
function useBy(st) {
  const dates = (st.items || []).filter((r) => r.use_by && (r.quantity == null || r.quantity > 0.001)).map((r) => r.use_by.slice(0, 10)).sort();
  if (!dates.length) return "";
  const d = new Date(`${dates[0]}T12:00:00`);
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

async function openFood(foodId, { fresh = false } = {}) {
  let data;
  try { data = await api(`/api/foods/${foodId}`); } catch (err) { return toast(err.message); }
  const { stock: st, settings: s, recipe_units: learned = [], unit_choices: choices = [] } = data;
  const types = data.types || [];
  if (data.food_type && !types.includes(data.food_type)) types.push(data.food_type);
  const seg = (name, opts, cur) =>
    `<div class="seg" data-seg="${name}">${opts.map(([v, l]) => `<button type="button" data-v="${v}" class="${v === cur ? "on" : ""}">${l}</button>`).join("")}</div>`;
  const buys = (s.units || []).filter((u) => u.buy);
  openSheet(`
    <h2>${esc(st.food_name)}</h2>
    ${fresh ? `<p class="intro"><b>New to your pantry.</b> Choose how Mise tracks it and its units, then tap Save settings.</p>` : ""}
    <div class="muted">${st.tracking === "quantity" ? `On hand: <b>${esc(st.display)}</b>` : st.tracking === "staple" ? "Staple: always counted as on hand" : st.have ? "On hand" : "Out"}${useBy(st) ? ` · use by ${esc(useBy(st))}` : ""}</div>

    ${st.tracking === "quantity" ? `
      ${buys.length ? `<div class="quick">${buys.map((u) => `<button class="ghost small" data-quick="${esc(u.name)}">+ 1 ${esc(u.name)}</button>`).join("")}</div>` : ""}
      <div class="grid2">
        <div><label for="amt">Amount</label>
          <input id="amt" placeholder="${esc(amountHint(s))}"></div>
        <div><label for="useby">Use by (optional)</label><input id="useby" type="date"></div>
      </div>
      <div class="row-actions">
        <button data-act="add">Add</button>
        <button class="ghost" data-act="use">Use</button>
        <button class="ghost" data-act="set">Set to this</button>
      </div>` : st.tracking === "presence" ? `
      <div class="row-actions"><button data-act="${st.have ? "use" : "add"}">${st.have ? "Mark as out" : "Mark as on hand"}</button></div>` : ""}
    <div class="row-actions left"><button class="ghost small with-icon to-list-text${listedFood(foodId) ? " on" : ""}" id="toList" data-list-food="${foodId}">${listedFood(foodId) ? `${LIST_ON} On the shopping list` : `${LIST_ADD} ${esc(listLabel(s))}`}</button></div>

    <label for="ftype">Food type</label>
    <select id="ftype">
      ${types.map((t) => `<option ${t === data.food_type ? "selected" : ""}>${esc(t)}</option>`).join("")}
      <option value="__new">New type…</option>
    </select>
    <div class="sub muted small-print">${data.food_type_picked
      ? `You picked this. <button class="link" id="guessType">Let Mise guess instead</button>`
      : "Mise's guess from the name. Pick another to change it."}</div>

    <div id="stockedBox" ${s.tracking === "staple" ? "hidden" : ""}>
      <div class="section-title">When it runs out</div>
      ${seg("keep", [["1", "Restock"], ["0", "Don’t restock"]], s.keep_stocked === false ? "0" : "1")}
      <p class="muted small-print" id="keepHint">${keepHint(s.keep_stocked !== false)}</p>
    </div>

    <div class="section-title">How Mise tracks it</div>
    ${seg("tracking", [["quantity", "Count it"], ["presence", "Have / don't"], ["staple", "Staple"]], s.tracking)}
    <div id="qtyfields" ${s.tracking === "quantity" ? "" : "hidden"}>
      ${s.starter && !s.uses_starter && s.saved ? `<div class="banner card"><div class="grow"><b>Use the usual setup?</b>
        <div class="sub">${esc(cap(s.starter.summary))}. Your stock stays the same.</div></div>
        <button class="small" id="starter">Use it</button></div>` : ""}
      <div id="units"></div>
      <label for="minamt">Running low below</label>
      <input id="minamt" value="${esc(s.min_text ?? "")}" placeholder="e.g. 2 (optional, for Home Assistant)">
      <details class="advanced"><summary>Weight (for barcodes and recipes in grams)</summary>
        <div class="grid2">
          <div><label for="gpc">Grams per cup</label><input id="gpc" inputmode="decimal" value="${s.grams_per_cup ?? ""}" placeholder="${s.effective_grams_per_cup ?? ""}"></div>
          <div><label for="gpp">Grams per piece</label><input id="gpp" inputmode="decimal" value="${s.grams_per_piece ?? ""}" placeholder="${s.effective_grams_per_piece ?? ""}"></div>
        </div>
        <p class="muted small-print">Common foods come pre-filled (shown greyed). You only need these when a barcode or recipe gives grams and nothing else links them.</p>
      </details>
    </div>
    <div class="row-actions"><button class="ghost" id="saveSettings">Save settings</button></div>

    <div class="section-title">Name</div>
    <div class="row-actions left">
      <button class="ghost small" id="rename">Rename or change food</button>
      ${data.in_pantry ? `<button class="ghost small danger" id="removeFood">Remove from pantry</button>` : ""}
    </div>
  `, (el) => {
    onSheetClose = refreshPantry;
    $("#toList", el).addEventListener("click", (e) => listFood(foodId, e.currentTarget));
    $("#rename", el).addEventListener("click", () => openChangeFood(foodId, st.food_name));
    $("#removeFood", el)?.addEventListener("click", async () => {
      const n = data.barcodes;
      const codes = n ? ` and forgets its ${n === 1 ? "barcode" : `${n} barcodes`} (the next scan asks again)` : "";
      if (!confirm(`Remove ${st.food_name} from your pantry?\n\nThis clears its stock and units${codes}. ` +
        `The food stays in Mealie, since recipes may use it.`)) return;
      try {
        const r = await api(`/api/foods/${foodId}`, { method: "DELETE" });
        toast(r.event.summary);
        closeSheet(); render();
      } catch (err) { toast(err.message); }
    });
    const picks = { tracking: s.tracking };
    // Units being edited: the saved ones, plus (for a food never set up) its usual ones.
    const form = {
      units: (s.units || []).map((u) => ({ ...u })),
      count: s.count_unit || "",
    };
    if (!form.units.length && !s.saved && s.starter) {
      form.units = s.starter.units.map((u) => ({ ...u }));
      form.count = s.starter.count_unit;
    }
    const drawUnits = () => { $("#units", el).innerHTML = unitsHtml(form, s, learned, choices); };
    drawUnits();

    el.querySelectorAll("[data-seg]").forEach((g) =>
      g.addEventListener("click", async (e) => {
        const b = e.target.closest("button"); if (!b) return;
        if (g.dataset.seg === "keep") {
          // Saved right away: it isn't part of Save settings.
          const keep = b.dataset.v === "1";
          if (keep === (s.keep_stocked !== false)) return;
          if (await setKeepStocked(foodId, st.food_name, keep, { undoable: false })) {
            s.keep_stocked = keep;
            g.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
            $("#keepHint", el).textContent = keepHint(keep);
          }
          return;
        }
        picks[g.dataset.seg] = b.dataset.v;
        g.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
        $("#qtyfields", el).hidden = picks.tracking !== "quantity";
        $("#stockedBox", el).hidden = picks.tracking === "staple";
        if (picks.tracking === "quantity" && !form.units.length && s.starter) {
          form.units = s.starter.units.map((u) => ({ ...u }));
          form.count = s.starter.count_unit;
          drawUnits();
        }
      }),
    );

    // Unit rows: edits go straight into `form`.
    const units = $("#units", el);
    units.addEventListener("input", (e) => {
      const row = e.target.closest("[data-u]");
      if (e.target.id === "count") { form.count = e.target.value; return; }
      if (!row) return;
      const u = row.dataset.u === "new" ? null : form.units[Number(row.dataset.u)];
      if (e.target.classList.contains("u-name") && u) u.name = e.target.value;
      if (e.target.classList.contains("u-amt") && u) u.amount = e.target.value.trim() === "" ? null : Number(e.target.value);
      if (e.target.classList.contains("u-of") && u) u.of = e.target.value || null;
    });
    units.addEventListener("change", (e) => {
      if (e.target.id === "count") {
        if (e.target.value === "__other") {
          const name = (prompt("What do you count it in? (e.g. egg, head, can)") || "").trim().toLowerCase();
          if (name) { form.count = name; if (!form.units.some((u) => u.name === name)) form.units.push({ name }); }
          return drawUnits();
        }
        form.count = e.target.value;
        return drawUnits();
      }
      if (e.target.name === "defbuy") {
        form.units.forEach((u, i) => (u.default_buy = String(i) === e.target.value));
      }
      // A learned recipe unit becomes one of the food's units once you say what it is.
      const row = e.target.closest("[data-learned]");
      if (row) {
        const name = row.dataset.learned;
        const amt = $(".u-amt", row).value.trim();
        const i = form.units.findIndex((u) => u.name === name);
        if (!amt) { if (i >= 0) form.units.splice(i, 1); return; }
        const unit = { name, amount: Number(amt), of: $(".u-of", row).value || null, recipe: true };
        if (i >= 0) form.units[i] = unit; else form.units.push(unit);
      }
    });
    units.addEventListener("click", (e) => {
      const del = e.target.closest(".u-del");
      if (del) { form.units.splice(Number(del.closest("[data-u]").dataset.u), 1); return drawUnits(); }
      const add = e.target.closest("[data-addunit]");
      if (add) {
        const kind = add.dataset.addunit;
        const name = (prompt(kind === "buy" ? "What's the size called? (e.g. box, 5 lb bag, dozen)" : "Which unit? (e.g. clove, pinch, can)") || "").trim().toLowerCase();
        if (!name) return;
        if (form.units.some((u) => u.name === name)) return toast(`${st.food_name} already has a ${name}`);
        form.units.push({ name, amount: null, of: form.count || null, buy: kind === "buy", recipe: kind === "recipe",
          default_buy: kind === "buy" && !form.units.some((u) => u.buy) });
        drawUnits();
        $(`[data-u="${form.units.length - 1}"] .u-amt`, el)?.focus();
      }
    });

    el.querySelectorAll("[data-quick]").forEach((b) =>
      b.addEventListener("click", async () => {
        const res = await change(foodId, "add", { amount_text: `1 ${b.dataset.quick}` });
        if (res) { closeSheet(); render(); }
      }),
    );
    el.querySelectorAll("[data-act]").forEach((b) =>
      b.addEventListener("click", async () => {
        const text = $("#amt", el)?.value.trim();
        const body = text ? { amount_text: text } : {};
        const useByDate = $("#useby", el)?.value;
        if (b.dataset.act === "add" && useByDate) body.use_by = useByDate;
        if (b.dataset.act !== "add" && st.tracking === "quantity" && !text) return toast("Type an amount first");
        const res = await change(foodId, b.dataset.act, body);
        if (res) { closeSheet(); render(); }
      }),
    );
    const setType = async (food_type) => {
      try {
        const r = await api(`/api/foods/${foodId}/type`, { method: "PUT", body: { food_type } });
        toast(r.food_type_picked ? `Moved ${st.food_name} to ${r.food_type}` : `${st.food_name}: ${r.food_type} (Mise's guess)`);
        openFood(foodId);
        if (state.tab === "pantry") loadFoods($("#q")?.value.trim() || "");
      } catch (err) { toast(err.message); }
    };
    $("#ftype", el).addEventListener("change", (e) => {
      if (e.target.value !== "__new") return setType(e.target.value);
      const name = (prompt("Name the new food type (e.g. Baby food, Baking mixes)") || "").trim();
      if (name) return setType(name);
      e.target.value = data.food_type;
    });
    $("#guessType", el)?.addEventListener("click", () => setType(null));
    $("#starter", el)?.addEventListener("click", async () => {
      try {
        await api(`/api/foods/${foodId}/starter`, { method: "POST" });
        toast(`${st.food_name}: ${s.starter.summary}`);
        openFood(foodId);
      } catch (err) { toast(err.message); }
    });
    $("#saveSettings", el).addEventListener("click", async () => {
      const num = (id) => { const v = $(id, el).value.trim(); return v === "" ? null : Number(v); };
      const quantity = picks.tracking === "quantity";
      try {
        await api(`/api/foods/${foodId}/settings`, {
          method: "PUT",
          body: {
            food_name: st.food_name, tracking: picks.tracking, base_unit: s.base_unit,
            grams_per_cup: num("#gpc"), grams_per_piece: num("#gpp"),
            units: form.units.filter((u) => (u.name || "").trim()),
            count_unit: form.count || null,
            min_text: quantity ? $("#minamt", el).value.trim() || null : null,
          },
        });
        toast(`Saved ${st.food_name}`);
        if (quantity) openFood(foodId); else { closeSheet(); render(); }
      } catch (err) { toast(err.message); }
    });
  });
}

function keepHint(keep) {
  return keep ? "Shows in Low / Out when it runs out (or runs low)."
    : "Stays out of the Low / Out list, even when it runs out.";
}

// Rename a pantry food. Mealie foods are shared with recipes, so this doesn't rename the
// Mealie food: it moves the pantry entry (stock, units, barcodes) to the food you pick,
// creating it in Mealie when there's none by that name.
function openChangeFood(foodId, current) {
  let chosen = null;
  const pick = (f) => `<button type="button" class="pick ${chosen?.id === f.id ? "on" : ""}" data-id="${esc(f.id)}" data-name="${esc(f.name)}">${esc(f.name)}</button>`;
  openSheet(`
    <h2>Rename ${esc(current)}</h2>
    <label for="newName">What is it really?</label>
    <input id="newName" type="search" value="${esc(current)}" autocomplete="off">
    <div class="picks" id="found"></div>
    <p class="muted small-print">Its stock, units and barcodes move to the food you pick, or to a new Mealie food
      with the name you type. The Mealie food “${esc(current)}” stays as it is, since recipes may use it.</p>
    <div class="row-actions">
      <button class="ghost" id="changeCancel">Cancel</button>
      <button id="changeOk" disabled>Rename</button>
    </div>`, (el) => {
    const input = $("#newName", el);
    const ok = $("#changeOk", el);
    const refresh = () => {
      const typed = input.value.trim();
      ok.disabled = !chosen && (!typed || sameName(typed, current));
      ok.textContent = chosen ? `Move to ${chosen.name}` : typed && !sameName(typed, current) ? `Rename to “${typed}”` : "Rename";
    };
    el.addEventListener("click", (e) => {
      const p = e.target.closest(".pick"); if (!p) return;
      chosen = chosen?.id === p.dataset.id ? null : { id: p.dataset.id, name: p.dataset.name };
      el.querySelectorAll(".pick").forEach((x) => x.classList.toggle("on", x.dataset.id === chosen?.id));
      refresh();
    });
    let t;
    input.addEventListener("input", () => {
      chosen = null; refresh();
      clearTimeout(t);
      const q = input.value.trim();
      t = setTimeout(async () => {
        if (!q || sameName(q, current)) return ($("#found", el).innerHTML = "");
        try {
          const { foods } = await api(`/api/pantry?q=${encodeURIComponent(q)}`);
          const others = foods.filter((f) => f.food_id !== foodId).slice(0, 12);
          $("#found", el).innerHTML = others.length
            ? `<span class="muted">Or is it one of these?</span>${others.map((f) => pick({ id: f.food_id, name: f.food_name })).join("")}`
            : `<span class="muted">Mealie has no food called “${esc(q)}”, so Mise will create it.</span>`;
        } catch (err) { $("#found", el).textContent = err.message; }
      }, 250);
    });
    input.focus(); input.select();
    $("#changeCancel", el).addEventListener("click", () => openFood(foodId));
    ok.addEventListener("click", async () => {
      const body = chosen ? { food_id: chosen.id } : { name: input.value.trim() };
      try {
        const r = await api(`/api/foods/${foodId}/move`, { method: "POST", body });
        toast(r.created ? `${r.event.summary} (new in Mealie)` : r.event.summary);
        if (state.tab === "pantry") loadFoods($("#q")?.value.trim() || "");
        openFood(r.food_id);
      } catch (err) { toast(err.message); }
    });
  });
}

const cap = (t) => (t ? t[0].toUpperCase() + t.slice(1) : "");

function amountHint(s) {
  const buy = (s.units || []).find((u) => u.default_buy);
  if (!s.count_unit && s.base_unit !== "piece") {
    const eg = s.base_unit === "g" ? "500 g" : "250 ml";
    return buy ? `e.g. ${eg} or 1 ${buy.name}` : `e.g. ${eg}, 1 cup`;
  }
  return buy ? `e.g. 2 ${s.count_label} or 1 ${buy.name}` : `e.g. 2 ${s.count_label}`;
}

// The three unit sections: how it's bought, what it's counted in, what recipes ask for.
function unitsHtml(form, s, learned, choices) {
  const names = form.units.map((u) => u.name).filter(Boolean);
  const ofOptions = (self, cur) => {
    const opts = [...new Set([...names.filter((n) => n !== self), ...(form.count && form.count !== self ? [form.count] : []), ...choices])];
    if (cur && !opts.includes(cur)) opts.unshift(cur);
    return `<option value="">…</option>` + opts.map((o) => `<option ${o === cur ? "selected" : ""}>${esc(o)}</option>`).join("");
  };
  const saved = Object.fromEntries((s.units || []).map((u) => [u.name, u]));
  const note = (u) => {
    const was = saved[u.name];
    if (!was || was.amount !== u.amount || was.of !== u.of) return "";
    return was.relation ? `<div class="sub ok">${esc(was.relation)}</div>` : "";
  };
  const row = (u, i, { buy = false } = {}) => `
    <div class="unit-row" data-u="${i}">
      <div class="unit-line">
        ${buy ? `<input type="radio" name="defbuy" value="${i}" ${u.default_buy ? "checked" : ""} aria-label="Usual size">` : ""}
        <span>1</span><input class="u-name" value="${esc(u.name)}" aria-label="Unit">
        <span>=</span><input class="u-amt" inputmode="decimal" value="${u.amount ?? ""}" placeholder="?" aria-label="How many">
        <select class="u-of" aria-label="Of what">${ofOptions(u.name, u.of)}</select>
        <button type="button" class="icon u-del" aria-label="Remove">✕</button>
      </div>${note(u)}
    </div>`;

  const buyRows = form.units.map((u, i) => (u.buy ? row(u, i, { buy: true }) : "")).join("");
  const countOwn = form.units.findIndex((u) => u.name === form.count && !u.buy);
  const countOptions = [...new Set([...names, ...(form.count ? [form.count] : []), ...choices])];
  const recipeRows = form.units.map((u, i) => (!u.buy && i !== countOwn ? row(u, i) : "")).join("");
  const known = new Set(names);
  const learnedRows = learned.filter((r) => r.name && !known.has(r.name) && r.name !== form.count).map((r) => r.converts
    ? `<div class="unit-row learned"><div class="unit-line"><b>${esc(r.name)}</b><span class="sub">${esc(r.relation || "converts")} · ${r.recipes} recipe${r.recipes === 1 ? "" : "s"}</span></div></div>`
    : `<div class="unit-row learned" data-learned="${esc(r.name)}"><div class="unit-line">
        <span>1</span><b>${esc(r.name)}</b><span>=</span>
        <input class="u-amt" inputmode="decimal" placeholder="?" aria-label="How many">
        <select class="u-of" aria-label="Of what">${ofOptions(r.name, form.count)}</select></div>
        <div class="sub warn">Used in ${r.recipes} recipe${r.recipes === 1 ? "" : "s"}; Mise can't convert it yet</div></div>`).join("");

  return `
    <div class="section-title">You buy it as</div>
    <div class="card units">${buyRows || `<p class="muted pad">Nothing yet. Add the sizes you usually buy.</p>`}
      <button type="button" class="link pad" data-addunit="buy">+ Add a size</button></div>
    ${buyRows ? `<p class="muted small-print">The dot marks the usual size: what a shortfall goes on the shopping list as.</p>` : ""}

    <div class="section-title">Keep count in</div>
    <select id="count">${form.count ? "" : `<option value="" selected>${esc(s.count_label)}</option>`}
      ${countOptions.map((o) => `<option ${o === form.count ? "selected" : ""}>${esc(o)}</option>`).join("")}
      <option value="__other">Something else…</option></select>
    ${countOwn >= 0 ? `<div class="card units">${row(form.units[countOwn], countOwn)}</div>` : ""}

    <div class="section-title">Recipes use</div>
    <div class="card units">${recipeRows}${learnedRows || (recipeRows ? "" : `<p class="muted pad">Units from your recipes show up here once Mise has checked one. Cups, tablespoons and the like already work.</p>`)}
      <button type="button" class="link pad" data-addunit="recipe">+ Add a unit</button></div>`;
}

// ---- recipes -----------------------------------------------------------

async function renderRecipes() {
  $("#title").textContent = "Recipes";
  if (state.recipe) return renderCheck(state.recipe.slug, state.recipe.servings);
  view.innerHTML = `<div class="search"><input id="rq" type="search" placeholder="Search recipes"></div><div id="rlist"><p class="empty">Loading…</p></div>`;
  const load = async (q) => {
    try {
      const { recipes } = await api(`/api/recipes${q ? `?q=${encodeURIComponent(q)}` : ""}`);
      $("#rlist").innerHTML = recipes.length
        ? `<ul class="list card">${recipes.map((r) => `<li><button class="row" data-slug="${esc(r.slug)}"><div class="name">${esc(r.name)}</div></button><span class="muted">›</span></li>`).join("")}</ul>`
        : `<p class="empty">No recipes found.</p>`;
      $("#rlist").querySelectorAll("[data-slug]").forEach((b) =>
        b.addEventListener("click", () => { state.recipe = { slug: b.dataset.slug }; renderCheck(b.dataset.slug); }),
      );
    } catch (err) { $("#rlist").innerHTML = `<p class="empty">${esc(err.message)}</p>`; }
  };
  $("#rq").addEventListener("input", (e) => { clearTimeout(searchTimer); searchTimer = setTimeout(() => load(e.target.value.trim()), 250); });
  load("");
}

const LABEL = { enough: "Enough", short: "Short", missing: "Out", staple: "Staple", cant_check: "Can’t check" };

async function renderCheck(slug, servings) {
  view.innerHTML = `<p class="empty">Checking…</p>`;
  let c;
  try { [c] = await Promise.all([api(`/api/recipes/${encodeURIComponent(slug)}/check${servings ? `?servings=${servings}` : ""}`), loadOnList()]); }
  catch (err) { view.innerHTML = `<p class="empty">${esc(err.message)}</p>`; return; }
  state.recipe = { slug, servings: c.servings };
  const short = (c.counts.short || 0) + (c.counts.missing || 0);
  view.innerHTML = `
    <button class="link" id="back">‹ All recipes</button>
    <div class="recipe-head"><h2>${esc(c.name)}</h2></div>
    <div class="summary">
      ${c.ready ? `<span class="pill enough">You have everything</span>` : `<span class="pill short">${short} to buy</span>`}
      ${c.counts.cant_check ? `<span class="pill cant_check">${c.counts.cant_check} can’t check</span>` : ""}
      ${c.servings ? `<span class="servings">Servings <input id="srv" type="number" min="1" step="1" inputmode="numeric" value="${c.servings}"></span>` : ""}
    </div>
    <ul class="list card">${c.lines.map(lineRow).join("")}</ul>
    <div class="row-actions">
      ${short ? `<button id="shortfall">Add ${short} to shopping list</button>` : ""}
      <button class="ghost" id="madeit">We made this</button>
    </div>
    <p class="muted" style="font-size:.85rem">Tapping “I Made This” in Mealie does the same within a minute.</p>
  `;
  $("#back").addEventListener("click", () => { state.recipe = null; renderRecipes(); });
  $("#srv")?.addEventListener("change", (e) => renderCheck(slug, Number(e.target.value) || undefined));
  view.querySelectorAll("[data-food]").forEach((el) => el.addEventListener("click", () => openFood(el.dataset.food)));
  $("#shortfall")?.addEventListener("click", () => addShortfall(slug, c.servings));
  view.querySelectorAll("[data-list-food], [data-list-text]").forEach((el) => el.addEventListener("click", () =>
    listTap(el, () => toList(`/api/recipes/${encodeURIComponent(slug)}/shopping-list`, {
      servings: c.servings || null, food_id: el.dataset.listFood || null, text: el.dataset.listText || null,
    }, el))));
  $("#madeit").addEventListener("click", async () => {
    try {
      const res = await api(`/api/recipes/${encodeURIComponent(slug)}/cooked`, {
        method: "POST", body: { servings: c.servings || null },
      });
      toast(res.event.summary, res.event);
      renderCheck(slug, c.servings);
    } catch (err) { toast(err.message); }
  });
}

function lineRow(l) {
  const hst = l.status === "short" || (l.status === "missing" && l.have_base != null) || (l.status === "enough" && l.need_base != null)
    ? `<div class="hst"><span>have <b>${esc(l.have_text)}</b></span><span>need <b>${esc(l.need_text)}</b></span>${l.short_text ? `<span>short <b>${esc(l.short_text)}</b></span>` : ""}</div>`
    : `<div class="sub">${esc(l.reason || l.need_text || "")}${l.source === "mealie" ? " · from Mealie’s on-hand" : ""}</div>`;
  const inner = `<div class="name">${esc(l.food_name)}</div>${hst}`;
  const what = l.food_id ? `data-list-food="${l.food_id}"` : `data-list-text="${esc(l.food_name)}"`;
  const label = l.food_id && l.need_text ? `Add ${l.need_text} ${l.food_name} to shopping list` : `Add ${l.food_name} to shopping list`;
  return `<li>${l.food_id ? `<button class="row" data-food="${l.food_id}">${inner}</button>` : `<div class="grow">${inner}</div>`}
    <span class="pill ${l.status}">${LABEL[l.status]}</span>${listBtn(what, label, l.food_id ? listedFood(l.food_id) : listedText(l.food_name))}</li>`;
}

// The shopping list to add to: the one this phone picked, the server's default, or ask.
// Calls go(listId) once there is one.
async function withList(go) {
  try {
    if (state.listId) return await go(state.listId);
    const { lists, default: def } = await api("/api/shopping-lists");
    if (def) return await go(def);
    if (!lists.length) return toast("Make a shopping list in Mealie first");
    openSheet(`<h2>Which list?</h2><ul class="list card">${lists.map((l) => `<li><button class="row" data-list="${l.id}"><div class="name">${esc(l.name)}</div></button></li>`).join("")}</ul>`,
      (el) => el.querySelectorAll("[data-list]").forEach((b) => b.addEventListener("click", () => {
        state.listId = b.dataset.list; save("mise.list", state.listId); closeSheet(); withList(go);
      })));
  } catch (err) { toast(err.message); }
}

// POST something onto the shopping list and say what went on.
function toList(path, body, btn) {
  return withList(async (listId) => {
    if (btn) btn.disabled = true;
    try {
      const res = await api(path, { method: "POST", body: { ...body, shopping_list_id: listId } });
      toast(res.message);
      if (btn) markListed(btn, res.items);
    } finally { if (btn) btn.disabled = false; }
  });
}

// Turn a list button (and any other for the same food on screen) green after adding.
function markListed(btn, items) {
  const id = btn.dataset.listFood;
  const text = btn.dataset.listText;
  if (id) onList.foods[id] = items.length ? items : onList.foods[id] || ["added"];
  else if (text) onList.notes.push(text);
  const same = id ? document.querySelectorAll(`[data-list-food="${CSS.escape(id)}"]`) : [btn];
  same.forEach((b) => {
    b.classList.add("on");
    if (b.classList.contains("to-list-text")) b.innerHTML = `${LIST_ON} On the shopping list`;
    else {
      b.innerHTML = LIST_ON;
      const title = `On the shopping list: ${(id ? onList.foods[id] : [text]).join(", ")}`;
      b.title = title; b.setAttribute("aria-label", title);
    }
  });
}

function addShortfall(slug, servings) {
  return toList(`/api/recipes/${encodeURIComponent(slug)}/shortfall`, { servings: servings || null });
}

// ---- list: Mealie's shopping list ---------------------------------------------------

// items and checked are what Mealie last said. Changes go one at a time, and what comes
// back is only shown once the last one is done, so quick taps don't flicker.
const groceries = { listId: null, lists: [], data: null, waiting: 0, seq: 0, queue: Promise.resolve(), sig: "" };
const CHECKED_SHOWN = 30;

async function renderList() {
  $("#title").textContent = "List";
  if (!groceries.data) view.innerHTML = `<p class="empty">Loading…</p>`;
  try {
    const res = await api("/api/shopping-lists");
    groceries.lists = res.lists;
    const known = (id) => res.lists.some((l) => l.id === id);
    if (!known(groceries.listId)) {
      groceries.data = null;
      groceries.listId = [state.listId, res.default].find(known) || res.lists[0]?.id || null;
    }
    if (!groceries.listId) { if (state.tab === "list") view.innerHTML = `<p class="empty">Make a shopping list in Mealie first.</p>`; return; }
    if (!groceries.waiting) await fetchList();
  } catch (err) {
    if (state.tab !== "list") return;
    view.innerHTML = `<p class="empty">${esc(err.message)}</p><div class="row-actions"><button class="ghost" id="listAgain">Try again</button></div>`;
    $("#listAgain").addEventListener("click", renderList);
    return;
  }
  if (state.tab !== "list") return;
  const { lists } = groceries;
  view.innerHTML = `
    ${lists.length > 1 ? `<div class="shop-head list-head"><select id="listPick" aria-label="Shopping list">${lists.map((l) => `<option value="${esc(l.id)}" ${l.id === groceries.listId ? "selected" : ""}>${esc(l.name)}</option>`).join("")}</select></div>` : ""}
    <form class="search" id="listAdd"><div class="search-field"><input id="addText" placeholder="Add to the list" aria-label="Add to the list"
      autocomplete="off" enterkeyhint="done" maxlength="300"></div><button type="submit" id="addGo" hidden>Add</button></form>
    <div id="suggest"></div>
    <div id="groceries"></div>`;
  $("#listPick")?.addEventListener("change", (e) => {
    setList(e.target.value);
    groceries.data = null;
    renderList();
  });
  mountAdd();
  $("#groceries").addEventListener("change", (e) => {
    if (e.target.type === "checkbox") tick(e.target.closest("[data-id]").dataset.id, e.target.checked);
  });
  $("#groceries").addEventListener("click", (e) => {
    const b = e.target.closest("[data-edit]");
    if (b) return openGrocery(b.dataset.edit);
    if (e.target.closest("#clearChecked")) clearChecked();
  });
  drawList();
}

// Picking a list here picks it for the whole device: the Shop tab and the add-to-list buttons too.
function setList(id) {
  groceries.listId = state.listId = id;
  save("mise.list", id);
  if (shop.listId !== id) { shop.listId = id; shop.lines = []; shop.sentMsg = ""; }
}

async function fetchList() {
  const seq = ++groceries.seq, id = groceries.listId;
  const data = await api(`/api/shopping-lists/${encodeURIComponent(id)}/items`);
  // Something changed or was tapped meanwhile: this answer is already old.
  if (seq !== groceries.seq || id !== groceries.listId || groceries.waiting) return false;
  groceries.data = data;
  return true;
}

function drawList() {
  const box = $("#groceries");
  if (!box || !groceries.data) return;
  const { items, checked } = groceries.data;
  const html = [];
  const types = [...new Set(items.map((i) => i.food_type))];
  for (const t of types) {
    html.push(`<div class="section-title">${esc(t)}</div><ul class="list card grocery">${items.filter((i) => i.food_type === t).map(groceryRow).join("")}</ul>`);
  }
  if (!items.length) html.push(`<p class="empty">${checked.length ? "All done." : "Nothing on this list."}</p>`);
  if (checked.length) {
    const more = checked.length - CHECKED_SHOWN;
    html.push(`<div class="list-tools done-tools"><span class="section-title">Checked off</span><button class="link" id="clearChecked">Clear</button></div>
      <ul class="list card grocery">${checked.slice(0, CHECKED_SHOWN).map(groceryRow).join("")}
      ${more > 0 ? `<li class="muted">and ${more} more</li>` : ""}</ul>`);
  }
  const now = html.join("");
  if (box.innerHTML && groceries.sig === now) return;
  groceries.sig = now;
  box.innerHTML = now;
}

function groceryRow(i) {
  const sub = [i.amount, i.note].filter(Boolean).join(" · ");
  return `<li data-id="${esc(i.id)}" class="${i.checked ? "done" : ""}">
    <label class="tick"><input type="checkbox" ${i.checked ? "checked" : ""} aria-label="Got ${esc(i.name)}"></label>
    <button class="row" data-edit="${esc(i.id)}"><div class="name">${esc(i.name)}</div>${sub ? `<div class="sub">${esc(sub)}</div>` : ""}
      ${i.warning ? `<div class="sub warn">Unit can’t be converted</div>` : ""}</button>
    ${i.in_stock && !i.checked ? `<span class="pill staple">${esc(i.in_stock)}</span>` : ""}</li>`;
}

// Make one change, after any before it, and show the list Mealie ends up with.
function changeList(path, opts, id = groceries.listId) {
  groceries.waiting++;
  groceries.seq++;
  const run = groceries.queue.then(async () => {
    try {
      const res = await api(path, opts);
      groceries.waiting--;
      onListAt = 0;  // the add-to-list buttons on other tabs should look again
      if (!groceries.waiting && id === groceries.listId) {
        groceries.data = { items: res.items, checked: res.checked };
        drawList();
      }
      if (res.message) {
        toast(res.message, null, res.undo.length ? { label: "Undo", run: () => changeList(
          `/api/shopping-lists/${encodeURIComponent(id)}/restore`, { method: "POST", body: { ids: res.undo } }, id).catch(() => {}) } : null);
      }
      return res;
    } catch (err) {
      groceries.waiting--;
      toast(err.message);
      if (!groceries.waiting) fetchList().then(() => { groceries.sig = ""; drawList(); }).catch(() => {});
      throw err;
    }
  });
  groceries.queue = run.catch(() => {});
  return run;
}

function tick(id, checked) {
  const d = groceries.data;
  const from = checked ? "items" : "checked", to = checked ? "checked" : "items";
  const item = d[from].find((i) => i.id === id);
  if (!item) return;
  // Show it straight away; Mealie's answer settles the order.
  item.checked = checked;
  d[from] = d[from].filter((i) => i !== item);
  const at = d[to].findIndex((i) => i.food_type === item.food_type);
  d[to].splice(checked ? 0 : at < 0 ? d[to].length : at, 0, item);
  drawList();
  changeList(`/api/shopping-items/${encodeURIComponent(id)}`, { method: "PUT", body: { checked } }).catch(() => {});
}

function clearChecked() {
  groceries.data.checked = [];
  drawList();
  changeList(`/api/shopping-lists/${encodeURIComponent(groceries.listId)}/checked`, { method: "DELETE" }).catch(() => {});
}

function mountAdd() {
  const input = $("#addText"), box = $("#suggest"), go = $("#addGo");
  let timer, asked = 0;
  const reset = () => { clearTimeout(timer); asked++; box.innerHTML = ""; go.hidden = !input.value.trim(); };
  const add = async (body) => {
    const typed = input.value;
    input.value = "";
    reset();
    input.focus();  // usually there's another one to add
    try { await changeList(`/api/shopping-lists/${encodeURIComponent(groceries.listId)}/items`, { method: "POST", body }); }
    catch { if (!input.value) { input.value = typed; go.hidden = false; } }
  };
  $("#listAdd").addEventListener("submit", (e) => {
    e.preventDefault();
    if (input.value.trim()) add({ text: input.value.trim() });
  });
  input.addEventListener("input", () => {
    const q = input.value.trim();
    go.hidden = !q;
    clearTimeout(timer);
    if (q.length < 2) return reset();
    timer = setTimeout(async () => {
      const n = ++asked;
      try {
        const { foods } = await api(`/api/shopping-lists/suggest?q=${encodeURIComponent(q)}`);
        if (n !== asked) return;
        box.innerHTML = foods.length ? `<ul class="list card suggest">${foods.map((f, i) => `<li><button class="row" data-s="${i}" type="button">
          <span class="name">${esc(f.name)}</span>${f.amount ? ` <span class="sub">${esc(f.amount)}</span>` : ""}</button></li>`).join("")}</ul>` : "";
        box.onclick = (e) => {
          const b = e.target.closest("[data-s]");
          if (b) add({ text: foods[Number(b.dataset.s)].amount, food_id: foods[Number(b.dataset.s)].food_id });
        };
      } catch { /* typing the whole name still works */ }
    }, 250);
  });
}

function openGrocery(id) {
  const all = [...groceries.data.items, ...groceries.data.checked];
  const item = all.find((i) => i.id === id);
  if (!item) return;
  $("#toast").hidden = true;  // it would cover the form
  const { lists } = groceries;
  openSheet(`<h2>${esc(item.name)}</h2>
    ${item.in_stock ? `<p class="muted">In the pantry: ${esc(item.in_stock.replace(/^have /, ""))}</p>` : ""}
    <form id="groceryForm">
      ${item.food_id ? "" : `<label for="gName">Name</label><input id="gName" value="${esc(item.name)}" required maxlength="300">`}
      <label for="gAmount">Amount</label><input id="gAmount" value="${esc(item.amount)}" placeholder="2, or 2 lb" autocomplete="off" maxlength="100">
      ${item.food_id ? `<label for="gNote">Note</label><input id="gNote" value="${esc(item.note)}" maxlength="500">` : ""}
      ${lists.length > 1 ? `<label for="gList">List</label><select id="gList">${lists.map((l) => `<option value="${esc(l.id)}" ${l.id === groceries.listId ? "selected" : ""}>${esc(l.name)}</option>`).join("")}</select>` : ""}
      <p class="sub warn" id="gErr"></p>
      <div class="row-actions"><button type="button" class="ghost danger" id="gDelete">Delete</button><button type="submit">Save</button></div>
    </form>`, (el) => {
    $("#gDelete", el).addEventListener("click", () => {
      closeSheet();
      changeList(`/api/shopping-items/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
    });
    $("#groceryForm", el).addEventListener("submit", async (e) => {
      e.preventDefault();
      const body = {};
      const put = (key, sel, was) => { const v = $(sel, el)?.value.trim(); if (v !== undefined && v !== was) body[key] = v; };
      put("name", "#gName", item.name);
      put("amount", "#gAmount", item.amount);
      put("note", "#gNote", item.note);
      put("list_id", "#gList", groceries.listId);
      if (!Object.keys(body).length) return closeSheet();
      const b = $("button[type=submit]", el);
      b.disabled = true;
      try {
        await changeList(`/api/shopping-items/${encodeURIComponent(id)}`, { method: "PUT", body });
        closeSheet();
        if (body.list_id) toast(`Moved to ${lists.find((l) => l.id === body.list_id)?.name}`);
      } catch (err) { $("#toast").hidden = true; $("#gErr", el).textContent = cap(err.message); b.disabled = false; }
    });
  });
}

// Mealie and other phones change the list too.
async function checkList() {
  if (document.hidden || state.tab !== "list" || !state.token || !groceries.listId || !$("#groceries") || groceries.waiting) return;
  try { if (await fetchList()) drawList(); } catch { /* offline: try again next time */ }
}
setInterval(checkList, 10_000);
document.addEventListener("visibilitychange", checkList);

// ---- shop: the shopping list, sent to a Kroger pickup cart ------------------------
//
// The tab only shows when Mise has Kroger keys. Kroger's API can add to a cart but not
// read it or check out, so this screen reviews what goes and Kroger's app does the rest.

const shop = { status: null, listId: null, lines: [], picks: {}, sentMsg: "", version: null, loadedAt: 0, busy: false };
const orderVersion = async (listId) => (await api(`/api/kroger/order/version?shopping_list_id=${encodeURIComponent(listId)}`)).version;

async function loadKroger() {
  try { shop.status = await api("/api/kroger"); } catch { return; }
  $('#tabs [data-tab="shop"]').hidden = !shop.status.configured;
}

async function renderShop() {
  $("#title").textContent = "Shop";
  if (!shop.lines.length) view.innerHTML = `<p class="empty">Loading…</p>`;
  await loadKroger();
  if (state.tab !== "shop") return;
  const st = shop.status;
  if (!st) { view.innerHTML = `<p class="empty">Can't reach Mise.</p>`; return; }
  if (!st.configured) { view.innerHTML = `<p class="empty">Kroger isn't set up. The README says how.</p>`; return; }
  if (!st.connected) return renderKrogerConnect();
  if (!st.store) return renderKrogerStore();
  return renderOrder();
}

function renderKrogerConnect() {
  const redirect = location.origin + shop.status.callback_path;
  view.innerHTML = `<div class="card setup">
    <h2>Connect Kroger</h2>
    <p class="muted">Send your shopping list to a Kroger pickup cart. One account for the whole household:
      everyone using Mise sends to the same cart.</p>
    <button id="krConnect">Sign in to Kroger</button>
    <p class="muted small-print">First time? Your Kroger developer app's redirect URI must be exactly:</p>
    <code class="copyable">${esc(redirect)}</code></div>`;
  $("#krConnect").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { location.href = (await api("/api/kroger/connect", { method: "POST", body: { origin: location.origin } })).url; }
    catch (err) { toast(err.message); e.target.disabled = false; }
  });
}

function renderKrogerStore() {
  shop.lines = [];
  view.innerHTML = `<div class="card setup">
    <h2>Pick your store</h2>
    <p class="muted">For prices and what's in stock. Kroger's app decides where you pick up, so use the same store there.</p>
    <form id="zipForm" class="inline-form"><input id="zip" inputmode="numeric" autocomplete="postal-code" maxlength="5"
      placeholder="ZIP code" aria-label="ZIP code"><button type="submit">Find</button></form></div>
    <div id="stores"></div>`;
  $("#zipForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const box = $("#stores");
    box.innerHTML = `<p class="empty">Looking…</p>`;
    try {
      const { stores } = await api(`/api/kroger/stores?zip=${encodeURIComponent($("#zip").value.trim())}`);
      box.innerHTML = stores.length ? `<ul class="list card">${stores.map((s) => `<li><button class="row" data-store="${esc(s.id)}">
        <div class="name">${esc(s.name)}</div><div class="sub">${esc(s.address)}</div></button><span class="muted">›</span></li>`).join("")}</ul>`
        : `<p class="empty">No stores near there.</p>`;
      box.querySelectorAll("[data-store]").forEach((b) => b.addEventListener("click", async () => {
        try { await api("/api/kroger/store", { method: "PUT", body: { store_id: b.dataset.store } }); renderShop(); }
        catch (err) { toast(err.message); }
      }));
    } catch (err) { box.innerHTML = `<p class="empty">${esc(err.message)}</p>`; }
  });
}

const money = (n) => `$${n.toFixed(2)}`;
// "16 oz · $3.49", or for things priced by weight "$1.29/lb · about $0.42 each".
const isPound = (p) => /^(1(\.0+)?\s*)?(lbs?|pounds?)\.?$/i.test(p.size.trim());
const priceText = (p) => {
  if (p.price == null) return p.size;
  if (!p.by_weight) return [p.size, money(p.price)].filter(Boolean).join(" · ");
  const rate = isPound(p) ? `${money(p.price)}/lb` : [p.size, money(p.price)].filter(Boolean).join(" · ");
  return p.each_price != null ? `${rate} · about ${money(p.each_price)} each` : rate;
};
const lineOn = (l) => shop.picks[l.key].on && !!l.product;

// A line starts ticked when there's something new to send and the store has it.
const startOn = (l) => l.pending && !!l.product?.available;

// quiet: a refresh nobody asked for, so it only touches the screen if it works and nothing's in the way.
async function renderOrder(quiet = false) {
  if (!shop.lines.length) view.innerHTML = `<p class="empty">Matching your list to Kroger…</p>`;
  let lists;
  try {
    const res = await api("/api/shopping-lists");
    lists = res.lists;
    if (!lists.some((l) => l.id === shop.listId)) {
      const wanted = [state.listId, res.default].find((id) => lists.some((l) => l.id === id));
      shop.listId = wanted || lists[0]?.id || null;
    }
    if (!shop.listId) { view.innerHTML = `<p class="empty">Make a shopping list in Mealie first.</p>`; return; }
    const asked = shop.listId;
    const version = await orderVersion(asked);  // read first, so a change during the load shows up as one
    const { lines } = await api(`/api/kroger/order?shopping_list_id=${encodeURIComponent(asked)}`);
    if (state.tab !== "shop" || asked !== shop.listId || (quiet && !canRefresh())) return;
    shop.version = version;
    shop.loadedAt = Date.now();
    // Keep what was ticked and typed here, unless the line itself changed since.
    const before = shop.picks;
    shop.lines = lines;
    shop.picks = {};
    for (const l of lines) {
      const sig = JSON.stringify([l.list_items, l.pending, l.product?.upc]);
      shop.picks[l.key] = before[l.key]?.sig === sig ? before[l.key] : { sig, on: startOn(l), qty: l.quantity };
    }
  } catch (err) {
    if (state.tab !== "shop" || quiet) return;
    view.innerHTML = `<p class="empty">${esc(err.message)}</p><div class="row-actions"><button class="ghost" id="krAgain">Try again</button>
      <button class="ghost" id="krSettings">Kroger settings</button></div>`;
    $("#krAgain").addEventListener("click", renderShop);
    $("#krSettings").addEventListener("click", openKrogerSettings);
    return;
  }
  drawOrder(lists);
}

function drawOrder(lists) {
  const { lines, status } = shop;
  view.innerHTML = `
    <div class="shop-head">
      ${lists.length > 1 ? `<select id="shopList" aria-label="Shopping list">${lists.map((l) => `<option value="${esc(l.id)}" ${l.id === shop.listId ? "selected" : ""}>${esc(l.name)}</option>`).join("")}</select>` : ""}
      <button class="link" id="krStore">${esc(status.store.name)} ›</button>
    </div>
    ${shop.sentMsg ? `<div class="banner card"><div class="grow"><b>${esc(shop.sentMsg)}</b>
      <div class="sub">Pick a pickup time and check out in Kroger.</div></div>
      <a class="btn small" href="${esc(status.cart_url)}" target="_blank" rel="noopener">Open cart</a></div>` : ""}
    ${lines.length ? `<div class="list-tools"><span class="muted" id="ticked"></span><button class="link" id="tickAll"></button></div>
      <ul class="list card shop-list">${lines.map(orderRow).join("")}</ul>
      <div class="send-bar"><button id="krSend"></button></div>`
      : `<p class="empty">Nothing on this list to buy.</p>`}`;
  $("#krStore").addEventListener("click", openKrogerSettings);
  $("#shopList")?.addEventListener("change", (e) => {
    shop.listId = e.target.value; shop.lines = []; shop.sentMsg = "";
    renderOrder();
  });
  if (!lines.length) return;
  drawTotals();
  const byKey = (el) => lines[Number(el.closest("[data-line]").dataset.line)];
  const ul = $(".shop-list");
  ul.addEventListener("change", (e) => {
    if (e.target.type !== "checkbox") return;
    shop.picks[byKey(e.target).key].on = e.target.checked;
    drawTotals();
  });
  ul.addEventListener("click", (e) => {
    const swap = e.target.closest("[data-swap]");
    if (swap) return openSwap(byKey(swap), lists);
    const keep = e.target.closest("[data-keep]");
    if (keep) return keepGuess(byKey(keep), keep);
    const step = e.target.closest("[data-pkg]");
    if (!step) return;
    const l = byKey(step), p = shop.picks[l.key];
    p.qty = Math.min(99, Math.max(1, p.qty + Number(step.dataset.pkg)));
    step.closest("li").outerHTML = orderRow(l, lines.indexOf(l));
    drawTotals();
  });
  // Select all leaves out what's already sent or not in stock: tick those one by one.
  $("#tickAll").addEventListener("click", () => {
    const on = !lines.some(lineOn);
    lines.forEach((l) => (shop.picks[l.key].on = on && startOn(l)));
    drawOrder(lists);
  });
  $("#krSend").addEventListener("click", sendOrder);
}

function orderRow(l, i) {
  const p = shop.picks[l.key], pr = l.product;
  const notes = [];
  if (l.sent) notes.push(`<div class="sub ok">✓ ${l.pending ? "Partly sent" : "Sent"} ${ago(l.sent.ts)} by ${esc(l.sent.user)}</div>`);
  if (pr && !pr.available) notes.push(`<div class="sub warn">Not available for pickup right now</div>`);
  else if (l.match && l.match !== "picked") notes.push(`<div class="sub warn">${l.match === "scanned" ? "From a barcode you scanned" : "Mise's guess"}
    <button class="link keep" data-keep>Always use this</button></div>`);
  if (pr?.by_weight && pr.price != null) notes.push(`<div class="sub">${pr.each_price == null ? "Sold by weight: not in the total"
    : `Estimate: ${pr.each_pounds ? `${money(pr.price)}/lb, ~${Number(pr.each_pounds.toFixed(2))} lb each` : "sold by weight"}`}</div>`);
  return `<li data-line="${i}">
    <label class="tick"><input type="checkbox" ${lineOn(l) ? "checked" : ""} ${pr ? "" : "disabled"} aria-label="Send ${esc(l.name)}"></label>
    ${pr?.image ? `<img class="thumb" src="${esc(pr.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="thumb"></span>`}
    <div class="grow">
      <div class="name">${esc(l.name)}</div>
      <div class="sub">List: ${esc(l.list_text)}</div>
      <button class="product" data-swap>${pr ? `${esc(pr.description)} <span class="link">Change</span>` : `<span class="link">Pick a product</span>`}</button>
      ${notes.join("")}
      ${pr ? `<div class="pkg"><span class="sub">${esc(pr.by_weight && pr.each_price != null ? `~${money(pr.each_price)} each` : priceText(pr))}</span><span class="stepper">
        <button class="icon" data-pkg="-1" aria-label="One less" ${p.qty <= 1 ? "disabled" : ""}>−</button>
        <span class="count" aria-label="How many">${p.qty}</span>
        <button class="icon" data-pkg="1" aria-label="One more">+</button></span></div>` : ""}
    </div></li>`;
}

function drawTotals() {
  const on = shop.lines.filter(lineOn);
  const total = on.reduce((sum, l) => sum + (l.product.each_price || 0) * shop.picks[l.key].qty, 0);
  const unknown = on.filter((l) => l.product.by_weight && l.product.each_price == null).length;
  $("#ticked").textContent = total ? `About ${money(total)}${unknown ? "" : " before tax"}${unknown ? ` + ${unknown} by weight` : ""}` : "";
  $("#tickAll").textContent = on.length ? "Select none" : "Select all";
  const b = $("#krSend");
  b.disabled = !on.length;
  b.textContent = on.length ? `Add ${on.length} of ${shop.lines.length} to Kroger cart` : "Tick what to send";
}

// Guesses aren't saved on their own: only a product someone says is right.
async function keepGuess(l, btn) {
  btn.disabled = true;
  try {
    await api("/api/kroger/pick", { method: "PUT", body: { key: l.key, product: productBody(l.product), shopping_list_id: shop.listId } });
    l.match = "picked";
    btn.closest("li").outerHTML = orderRow(l, shop.lines.indexOf(l));
  } catch (err) { toast(err.message); btn.disabled = false; }
}

async function sendOrder() {
  const b = $("#krSend");
  const lines = shop.lines.filter(lineOn);
  b.disabled = true;
  b.textContent = "Sending…";
  shop.busy = true;
  try {
    const res = await api("/api/kroger/order", { method: "POST", body: { lines: lines.map((l) => ({
      name: l.name, upc: l.product.upc, quantity: shop.picks[l.key].qty,
      list_items: l.list_items, again: !l.pending,
    })) } });
    shop.busy = false;
    shop.sentMsg = res.message;
    shop.lines = []; shop.picks = {};
    await renderShop();
    scrollTo(0, 0);
  } catch (err) {
    shop.busy = false;
    // A sheet, not a toast: "check your cart before sending again" has to stay until it's read.
    openSheet(`<h2>Not sent</h2><p>${esc(cap(err.message))}.</p><div class="row-actions"><button data-close>OK</button></div>`);
    if (state.tab === "shop" && $("#krSend")) drawTotals();
  }
}

const productBody = ({ upc, description, size, each_pounds }) => ({ upc, description, size, each_pounds });

function openSwap(line, lists) {
  openSheet(`<h2>${esc(line.name)}</h2>
    <p class="muted">List: ${esc(line.list_text)}. Mise remembers what you pick for next time.</p>
    <input id="krq" type="search" value="${esc(line.search)}" aria-label="Search Kroger" placeholder="Search Kroger" autocomplete="off">
    <div id="krFound"><p class="empty">Searching…</p></div>`, (el) => {
    let found = [], timer, asked = 0;
    const search = async (q) => {
      const box = $("#krFound", el), n = ++asked;
      if (q.length < 3) { box.innerHTML = `<p class="empty">Type at least 3 letters.</p>`; return; }
      try {
        const { products } = await api(`/api/kroger/products?q=${encodeURIComponent(q)}`);
        if (n !== asked) return;
        found = products;
        box.innerHTML = found.length ? `<ul class="list card">${found.map((p, i) => `<li>
          ${p.image ? `<img class="thumb" src="${esc(p.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="thumb"></span>`}
          <button class="row" data-product="${i}"><div class="wrap">${esc(p.description)}</div>
          <div class="sub">${esc([priceText(p), p.available ? "" : "not available for pickup"].filter(Boolean).join(" · "))}</div></button>
          ${p.upc === line.product?.upc ? `<span class="pill have">Current</span>` : ""}</li>`).join("")}</ul>`
          : `<p class="empty">Kroger has nothing for that.</p>`;
      } catch (err) { if (n === asked) box.innerHTML = `<p class="empty">${esc(err.message)}</p>`; }
    };
    $("#krq", el).addEventListener("input", (e) => {
      clearTimeout(timer);
      timer = setTimeout(() => search(e.target.value.trim()), 350);
    });
    $("#krFound", el).addEventListener("click", async (e) => {
      const b = e.target.closest("[data-product]"); if (!b) return;
      const product = found[Number(b.dataset.product)];
      try {
        const { quantity } = await api("/api/kroger/pick", { method: "PUT",
          body: { key: line.key, product: productBody(product), shopping_list_id: shop.listId } });
        Object.assign(line, { product, match: "picked", quantity });
        shop.picks[line.key] = { sig: JSON.stringify([line.list_items, line.pending, product.upc]), on: startOn(line), qty: quantity };
        closeSheet();
        drawOrder(lists);
      } catch (err) { toast(err.message); }
    });
    search(line.search);
  });
}

function openKrogerSettings() {
  const st = shop.status;
  openSheet(`<h2>Kroger</h2>
    <p>${esc(st.store?.name || "No store picked")}<br><span class="muted">${esc(st.store?.address || "")}</span></p>
    <p class="muted small-print">Connected by ${esc(st.connected_by)}, for everyone in the household.</p>
    <div class="row-actions"><button class="ghost" id="krChange">Change store</button>
      <button class="ghost danger" id="krOff">Disconnect Kroger</button></div>`, (el) => {
    $("#krChange", el).addEventListener("click", () => { closeSheet(); renderKrogerStore(); });
    $("#krOff", el).addEventListener("click", async () => {
      if (!confirm("Disconnect Kroger for everyone? Your picked products are kept.")) return;
      try { await api("/api/kroger/connection", { method: "DELETE" }); shop.lines = []; closeSheet(); renderShop(); }
      catch (err) { toast(err.message); }
    });
  });
}

// ---- keeping the order fresh ----
// The list changes in Mealie and on other phones, so look for changes while the order is on screen.
const SHOP_CHECK_MS = 10_000;
const SHOP_PRICES_MS = 10 * 60_000;
const canRefresh = () => !document.hidden && state.tab === "shop" && !!state.token && !shop.busy
  && $("#sheet").hidden && !!$("#krStore");
let checking = false;

async function checkOrder(back = false) {
  if (checking || !canRefresh()) return;
  checking = true;
  try {
    // Prices and stock are only looked up again on coming back: Kroger limits calls per day.
    if ((back && Date.now() - shop.loadedAt > SHOP_PRICES_MS) || (await orderVersion(shop.listId)) !== shop.version) {
      await loadKroger();
      if (!canRefresh()) return;
      if (shop.status.connected && shop.status.store) await renderOrder(true);
      else await renderShop();
    }
  } catch { /* offline: try again next time */ } finally { checking = false; }
}
setInterval(() => checkOrder(), SHOP_CHECK_MS);

document.addEventListener("visibilitychange", () => {
  if (document.hidden || state.tab !== "shop" || !state.token || !shop.status) return;
  // Coming back from Kroger's sign-in, which may open in another window.
  if (!shop.status.connected) renderShop();
  else checkOrder(true);
});

// ---- activity ----------------------------------------------------------

function ago(ts) {
  const s = (Date.now() - new Date(ts).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(ts).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

async function renderActivity() {
  $("#title").textContent = "Activity";
  view.innerHTML = `<p class="empty">Loading…</p>`;
  try {
    const { events } = await api("/api/activity");
    view.innerHTML = events.length
      ? `<ul class="list card">${events.map((e) => `<li><div class="grow">
          <div style="${e.undone_by ? "text-decoration:line-through;opacity:.6" : ""}">${esc(e.summary)}</div>
          <div class="sub">${esc(e.user)} · ${ago(e.ts)}</div></div>
          ${e.can_undo ? `<button class="ghost small" data-undo="${e.id}">Undo</button>` : ""}</li>`).join("")}</ul>`
      : `<p class="empty">Changes either of you make show up here, with undo.</p>`;
    view.querySelectorAll("[data-undo]").forEach((b) => b.addEventListener("click", () => undo(b.dataset.undo)));
  } catch (err) { view.innerHTML = `<p class="empty">${esc(err.message)}</p>`; }
}

// ---- shell -------------------------------------------------------------

$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest("[data-tab]");
  if (!b) return;
  if (state.tab === "recipes" && b.dataset.tab === "recipes") state.recipe = null;
  state.tab = b.dataset.tab;
  shop.sentMsg = "";
  onListAt = 0;  // a fresh look at the shopping list on each tab
  render();
});

$("#who").addEventListener("click", () => {
  openSheet(`<h2>${esc(state.me?.name)}</h2><p class="muted">Signed in with your Mealie token.</p>
    <div class="row-actions"><button class="ghost" id="out">Sign out</button></div>`,
    (el) => $("#out", el).addEventListener("click", () => { closeSheet(); signOut(); }));
});

async function render() {
  if (!state.token) return renderSignIn();
  if (!state.me) {
    try { state.me = await api("/api/me"); } catch { return; }
  }
  $("#tabs").hidden = false;
  $("#who").hidden = false;
  $("#who").textContent = state.me.name;
  if (!shop.status) loadKroger();
  document.querySelectorAll("#tabs [data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  if (state.tab === "pantry") return renderPantry($("#q")?.value || "");
  if (state.tab === "recipes") return renderRecipes();
  if (state.tab === "list") return renderList();
  if (state.tab === "shop") return renderShop();
  return renderActivity();
}

// Open a recipe check straight from a Mealie recipe action: /check/<slug>
const m = location.pathname.match(/^\/check\/([^/]+)/);
if (m) { state.tab = "recipes"; state.recipe = { slug: decodeURIComponent(m[1]) }; }

if (location.pathname === "/shop") state.tab = "shop";
if (location.pathname === "/list") state.tab = "list";

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
render();
