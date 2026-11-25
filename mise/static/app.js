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
function toast(text, event) {
  const t = $("#toast");
  t.innerHTML = `<span class="grow">${esc(text)}</span>${event?.can_undo ? `<button data-undo="${event.id}">Undo</button>` : ""}`;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 6000);
}
$("#toast").addEventListener("click", async (e) => {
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

function openSheet(html, onMount) {
  const sheet = $("#sheet");
  $(".sheet-body", sheet).innerHTML = html;
  sheet.hidden = false;
  onMount?.($(".sheet-body", sheet));
}
function closeSheet() { $("#sheet").hidden = true; }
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
      <label for="tok">Mealie API token</label>
      <input id="tok" autocomplete="off" autocapitalize="off" spellcheck="false" required>
      <div class="row-actions"><button type="submit">Sign in</button></div>
      <p id="err" class="muted"></p>
    </form>`;
  $("#signin").addEventListener("submit", async (e) => {
    e.preventDefault();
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
    <div class="search"><input id="q" type="search" placeholder="Search or add a food" value="${esc(q)}"></div>
    <div id="foods"><p class="empty">Loading…</p></div>`;
  const input = $("#q");
  input.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadFoods(input.value.trim()), 250);
  });
  loadBanners();
  await loadFoods(q);
}

// "Taken out for …" after I Made This, and the put-away tray.
async function loadBanners() {
  const box = $("#banners");
  if (!box) return;
  try {
    const [{ cooked }, { items }] = await Promise.all([api("/api/cooked/recent"), api("/api/put-away")]);
    const html = [];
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
  } catch { box.innerHTML = ""; }
}

function openPutAway(items) {
  openSheet(`
    <h2>Put away</h2>
    <p class="muted">Fix any amount that's wrong, then tap Done. Leave an amount blank to use the suggestion.</p>
    <ul class="list card">${items.map((it) => `
      <li data-item="${esc(it.item_id)}"><div class="grow">
        <div class="name">${esc(it.food_name || it.display)}</div>
        ${it.tracking === "quantity"
          ? `<input class="amt" placeholder="${esc(it.suggested_text || "how much?")}" ${it.needs_amount ? "required" : ""}>`
          : `<div class="sub">Mark as on hand</div>`}
      </div>
      <label class="skip"><input type="checkbox" class="skipbox"> Skip</label></li>`).join("")}
    </ul>
    <div class="row-actions"><button id="putDone">Done</button></div>`, (el) => {
    $("#putDone", el).addEventListener("click", async () => {
      const choices = [...el.querySelectorAll("[data-item]")].map((li) => ({
        item_id: li.dataset.item,
        amount_text: $(".amt", li)?.value.trim() || null,
        skip: $(".skipbox", li).checked,
      }));
      try {
        const { event } = await api("/api/put-away", { method: "POST", body: { items: choices } });
        closeSheet();
        if (event) toast(event.summary, event);
        render();
      } catch (err) { toast(err.message); }
    });
  });
}

async function loadFoods(q) {
  const box = $("#foods");
  if (!box) return;
  try {
    const { foods } = await api(`/api/pantry${q ? `?q=${encodeURIComponent(q)}` : ""}`);
    if (!foods.length) {
      box.innerHTML = q
        ? `<p class="empty">No food called “${esc(q)}” in Mealie.</p>`
        : `<p class="empty">Nothing tracked yet. Search for a food above to start, such as eggs or flour.</p>`;
      return;
    }
    const groups = { quantity: [], presence: [], staple: [] };
    foods.forEach((f) => groups[f.tracking].push(f));
    const titles = { quantity: "Counted", presence: "Have or don't", staple: "Staples (always have)" };
    box.innerHTML = Object.entries(groups)
      .filter(([, list]) => list.length)
      .map(([k, list]) => `<div class="section-title">${titles[k]}</div><ul class="list card">${list.map(foodRow).join("")}</ul>`)
      .join("");
    box.querySelectorAll("[data-food]").forEach((el) =>
      el.addEventListener("click", () => openFood(el.dataset.food)),
    );
    box.querySelectorAll("[data-step]").forEach((el) =>
      el.addEventListener("click", async (e) => {
        e.stopPropagation();
        const [id, dir] = el.dataset.step.split(":");
        await change(id, dir === "+" ? "add" : "use", { amount: 1 });
        loadFoods($("#q")?.value.trim() || "");
      }),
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

function foodRow(f) {
  const sub = f.tracking === "quantity" && f.package_label ? `usual: ${esc(f.package_label)}` :
    f.source === "mealie" ? "from Mealie’s on-hand" : "";
  let right;
  if (f.tracking === "quantity" && f.base_unit === "piece") {
    right = `<div class="stepper"><button class="icon" data-step="${f.food_id}:-" aria-label="One less">−</button>
      <span class="qty">${esc(f.display)}</span>
      <button class="icon" data-step="${f.food_id}:+" aria-label="One more">+</button></div>`;
  } else if (f.tracking === "quantity") {
    right = `<span class="qty">${esc(f.display)}</span>`;
  } else if (f.tracking === "presence") {
    right = `<button class="pill ${f.have ? "have" : "out"}" data-toggle="${f.food_id}:${f.have ? 1 : 0}">${f.have ? "Have" : "Out"}</button>`;
  } else {
    right = `<span class="pill staple">Staple</span>`;
  }
  return `<li><button class="row" data-food="${f.food_id}"><div class="name">${esc(f.food_name)}</div>
    ${sub ? `<div class="sub">${sub}</div>` : ""}</button>${right}</li>`;
}

async function change(foodId, action, body) {
  try {
    const res = await api(`/api/foods/${foodId}/${action}`, { method: "POST", body });
    toast(res.event.summary, res.event);
    return res;
  } catch (err) { toast(err.message); }
}

async function openFood(foodId) {
  let data;
  try { data = await api(`/api/foods/${foodId}`); } catch (err) { return toast(err.message); }
  const { stock: st, settings: s } = data;
  const seg = (name, opts, cur) =>
    `<div class="seg" data-seg="${name}">${opts.map(([v, l]) => `<button type="button" data-v="${v}" class="${v === cur ? "on" : ""}">${l}</button>`).join("")}</div>`;
  const unitWord = { g: "grams", ml: "millilitres", piece: "pieces" };
  openSheet(`
    <h2>${esc(st.food_name)}</h2>
    <div class="muted">${st.tracking === "quantity" ? `On hand: <b>${esc(st.display)}</b>` : st.tracking === "staple" ? "Staple: always counted as on hand" : st.have ? "On hand" : "Out"}</div>

    ${st.tracking === "quantity" ? `
      <label for="amt">Amount</label>
      <input id="amt" placeholder="${s.package_label ? `blank = one ${esc(s.package_label)}` : "e.g. 2 lb, 500 g, 3 cups, 6"}">
      <div class="row-actions">
        <button data-act="add">Add</button>
        <button class="ghost" data-act="use">Use</button>
        <button class="ghost" data-act="set">Set to this</button>
      </div>` : st.tracking === "presence" ? `
      <div class="row-actions"><button data-act="${st.have ? "use" : "add"}">${st.have ? "Mark as out" : "Mark as on hand"}</button></div>` : ""}

    <div class="section-title">How Mise tracks it</div>
    ${seg("tracking", [["quantity", "Count it"], ["presence", "Have / don't"], ["staple", "Staple"]], s.tracking)}
    <div id="qtyfields" ${s.tracking === "quantity" ? "" : "hidden"}>
      <label>Store amounts in</label>
      ${seg("base_unit", [["g", "Grams"], ["ml", "Millilitres"], ["piece", "Pieces"]], s.base_unit)}
      <div class="grid2">
        <div><label for="gpc">Grams per cup</label><input id="gpc" inputmode="decimal" value="${s.grams_per_cup ?? ""}" placeholder="${s.effective_grams_per_cup ?? ""}"></div>
        <div><label for="gpp">Grams per piece</label><input id="gpp" inputmode="decimal" value="${s.grams_per_piece ?? ""}" placeholder="${s.effective_grams_per_piece ?? ""}"></div>
      </div>
      <div class="grid2">
        <div><label for="pkg">Usual package size</label><input id="pkg" value="${esc(s.package_text ?? "")}" placeholder="e.g. 2 lb, 1 l, 12"></div>
        <div><label for="pkgname">Package name</label><input id="pkgname" value="${esc(s.package_label ?? "")}" placeholder="e.g. 2 lb bag"></div>
      </div>
      <p class="muted" style="font-size:.85rem">Mise stores ${esc(st.food_name)} in ${unitWord[s.base_unit]}. Grams per cup or piece let it compare recipes in cups or “2 eggs” against what you have; common foods come pre-filled (shown greyed).</p>
    </div>
    <div class="row-actions"><button class="ghost" id="saveSettings">Save settings</button></div>
  `, (el) => {
    const picks = { tracking: s.tracking, base_unit: s.base_unit };
    el.querySelectorAll("[data-seg]").forEach((g) =>
      g.addEventListener("click", (e) => {
        const b = e.target.closest("button"); if (!b) return;
        picks[g.dataset.seg] = b.dataset.v;
        g.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
        $("#qtyfields", el).hidden = picks.tracking !== "quantity";
      }),
    );
    el.querySelectorAll("[data-act]").forEach((b) =>
      b.addEventListener("click", async () => {
        const text = $("#amt", el)?.value.trim();
        const body = text ? { amount_text: text } : {};
        if (b.dataset.act !== "add" && st.tracking === "quantity" && !text) return toast("Type an amount first");
        const res = await change(foodId, b.dataset.act, body);
        if (res) { closeSheet(); render(); }
      }),
    );
    $("#saveSettings", el).addEventListener("click", async () => {
      const num = (id) => { const v = $(id, el).value.trim(); return v === "" ? null : Number(v); };
      const pkg = $("#pkg", el).value.trim();
      try {
        await api(`/api/foods/${foodId}/settings`, {
          method: "PUT",
          body: {
            food_name: st.food_name, tracking: picks.tracking, base_unit: picks.base_unit,
            grams_per_cup: num("#gpc"), grams_per_piece: num("#gpp"),
            package_text: pkg || null, package_label: $("#pkgname", el).value.trim() || pkg || null,
            unit_overrides: s.unit_overrides || {},
          },
        });
        toast(`Saved ${st.food_name}`);
        closeSheet(); render();
      } catch (err) { toast(err.message); }
    });
  });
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
  try { c = await api(`/api/recipes/${encodeURIComponent(slug)}/check${servings ? `?servings=${servings}` : ""}`); }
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
  return `<li>${l.food_id ? `<button class="row" data-food="${l.food_id}">${inner}</button>` : `<div class="grow">${inner}</div>`}
    <span class="pill ${l.status}">${LABEL[l.status]}</span></li>`;
}

async function addShortfall(slug, servings) {
  try {
    let listId = state.listId;
    if (!listId) {
      const { lists, default: def } = await api("/api/shopping-lists");
      listId = def;
      if (!listId) {
        if (!lists.length) return toast("Make a shopping list in Mealie first");
        return openSheet(`<h2>Which list?</h2><ul class="list card">${lists.map((l) => `<li><button class="row" data-list="${l.id}"><div class="name">${esc(l.name)}</div></button></li>`).join("")}</ul>`,
          (el) => el.querySelectorAll("[data-list]").forEach((b) => b.addEventListener("click", () => {
            state.listId = b.dataset.list; save("mise.list", state.listId); closeSheet(); addShortfall(slug, servings);
          })));
      }
    }
    const res = await api(`/api/recipes/${encodeURIComponent(slug)}/shortfall`, {
      method: "POST", body: { servings: servings || null, shopping_list_id: listId },
    });
    toast(res.message);
  } catch (err) { toast(err.message); }
}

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
  document.querySelectorAll("#tabs [data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  if (state.tab === "pantry") return renderPantry($("#q")?.value || "");
  if (state.tab === "recipes") return renderRecipes();
  return renderActivity();
}

// Open a recipe check straight from a Mealie recipe action: /check/<slug>
const m = location.pathname.match(/^\/check\/([^/]+)/);
if (m) { state.tab = "recipes"; state.recipe = { slug: decodeURIComponent(m[1]) }; }

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
render();
