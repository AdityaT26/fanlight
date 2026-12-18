/* Fanlight demo: a fresh reader, a topic picker, then a swipe deck ranked by the
   real engine. Every swipe is logged as an event and the next card comes from a
   new ranking that already includes it. No framework, no build step. */
"use strict";

const DEMO_FLAG = "fanlight:demo";
const BATCH = 8; // stories per ranking request
const PRELOAD = 6; // images fetched ahead of time
// After a swipe the deck waits this long for the ranking that includes it. If it
// is slower (a far-away server), the next card comes from the previous ranking,
// whose images are already loaded, and the new ranking takes over from the card after.
const FRESH_WAIT_MS = 600;
const LANGUAGE_NAMES = { english: "English", hindi: "हिन्दी" };
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const S = {
  meta: null,
  languages: new Set(["english"]),
  topics: new Set(),
  readerId: null,
  ranking: [],
  shown: new Set(),
  loaded: new Set(),
  broken: new Set(),
  images: new Map(),
  current: null,
  history: [],
  tally: { like: 0, pass: 0, skip: 0, save: 0 },
  saved: [], // stories saved for later, newest first
  breakMode: false, // a break from the reader's habits
  interests: new Map(),
  busy: false,
  seq: 0,
  hintSeen: false,
};

const $ = (selector, root = document) => root.querySelector(selector);
const el = (tag, attrs = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) node.append(child);
  return node;
};
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function setFlag(on) {
  try { on ? localStorage.setItem(DEMO_FLAG, "1") : localStorage.removeItem(DEMO_FLAG); } catch { /* storage off */ }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  if (!response.ok) {
    let detail = `${response.status}`;
    let body = null;
    try { body = await response.json(); detail = body.detail || detail; } catch { /* not JSON */ }
    throw Object.assign(new Error(detail), { body });
  }
  return response.status === 204 ? null : response.json();
}

function announce(text) { $("#announce").textContent = text; }

function age(hours) {
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min ago`;
  if (hours < 24) return `${Math.round(hours)} h ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? "yesterday" : `${days} days ago`;
}

/* ------------------------------------------------------------------ */
/* Step 1: topics                                                      */
/* ------------------------------------------------------------------ */

function drawSunrise() {
  const group = $(".sunrise .rays");
  const rays = 15;
  for (let i = 0; i < rays; i++) {
    const angle = Math.PI + (Math.PI * (i + 0.5)) / rays;
    const long = i % 2 === 0 ? 140 : 112;
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    group.append(line);
    line.setAttribute("x1", 200 + 38 * Math.cos(angle));
    line.setAttribute("y1", 150 + 38 * Math.sin(angle));
    line.setAttribute("x2", 200 + long * Math.cos(angle));
    line.setAttribute("y2", 150 + long * Math.sin(angle));
    line.setAttribute("stroke-width", i % 2 === 0 ? 2.2 : 1.2);
    line.setAttribute("opacity", i % 2 === 0 ? 0.95 : 0.55);
  }
  const hub = document.createElementNS("http://www.w3.org/2000/svg", "circle");
  hub.setAttribute("cx", 200); hub.setAttribute("cy", 150); hub.setAttribute("r", 26); hub.setAttribute("class", "hub");
  group.append(hub);
}

function chip(label, pressed, onToggle, lang) {
  return el("button", {
    type: "button", class: "chip", "aria-pressed": String(pressed), lang,
    onclick: (event) => {
      const now = event.currentTarget.getAttribute("aria-pressed") !== "true";
      if (onToggle(now) === false) return;
      event.currentTarget.setAttribute("aria-pressed", String(now));
    },
  }, label);
}

function renderSetup() {
  const meta = S.meta;
  $("#languages").replaceChildren(...meta.languages.map((name) => chip(
    LANGUAGE_NAMES[name] || name, S.languages.has(name),
    (on) => {
      if (!on && S.languages.size === 1) return false; // keep at least one language
      on ? S.languages.add(name) : S.languages.delete(name);
      return true;
    },
    name === "hindi" ? "hi" : undefined,
  )));
  const topics = meta.categories.filter((c) => c.count > 0);
  $("#topics").replaceChildren(...topics.map((c) => chip(c.name, S.topics.has(c.key), (on) => {
    on ? S.topics.add(c.key) : S.topics.delete(c.key);
    updateStart();
    return true;
  })));
  $("#topics").removeAttribute("aria-busy");
  updateStart();
}

function updateStart() {
  const n = S.topics.size;
  $("#topic-count").textContent = n ? `${n} picked` : "";
  const start = $("#start");
  start.disabled = n === 0;
  start.textContent = n === 0 ? "Pick at least one topic" : "Start reading";
}

async function loadMeta() {
  // A sleeping server can take a while to wake: keep trying, and say so.
  for (let attempt = 0; ; attempt++) {
    try {
      S.meta = await api("/api/meta");
      $("#setup-note").textContent = "";
      $("#wake-note").hidden = true;
      return;
    } catch (error) {
      $("#setup-note").textContent = attempt < 2
        ? "Connecting to the newsroom…"
        : "The server is waking up and fetching today's news. This takes a minute or two after a quiet spell.";
      showWakeNote(error.body?.note);
      await sleep(Math.min(1500 + attempt * 500, 4000));
    }
  }
}

/* The host's own words on why waking up is slow (FANLIGHT_HOSTING_NOTE). The last
   line, when there are several, is the signature. */
function showWakeNote(note) {
  if (!note || !$("#wake-note").hidden) return;
  const lines = note.split("\n").map((line) => line.trim()).filter(Boolean);
  const by = lines.length > 1 ? lines.pop() : "";
  $("#wake-note p").textContent = lines.join(" ");
  $("#wake-note .by").textContent = by;
  $("#wake-note").hidden = false;
}

async function start(event) {
  event.preventDefault();
  if (!S.topics.size || S.busy) return;
  S.busy = true;
  $("#start").disabled = true;
  $("#start").textContent = "Setting up your feed…";
  try {
    // The server sets a cookie for this reader, so the next visit picks up here.
    const session = await api("/api/demo/session", {
      method: "POST",
      body: { name: "Demo reader", languages: [...S.languages], categories: [...S.topics] },
    });
    S.readerId = session.reader.id;
    $("#welcome").hidden = true;
    $("#deck-screen").hidden = false;
    setStatus("Ranking today's stories for you…");
    S.busy = false;
    await refill();
    await advance();
    if (!S.hintSeen) showHint();
  } catch (error) {
    S.busy = false;
    $("#setup-note").textContent = `Could not start: ${error.message}. Try again.`;
    updateStart();
  }
}

/* A returning browser: the cookie names its reader, so skip the topic picker and
   deal from where they left off, with their saved stories and counts. */
async function resume(session) {
  const reader = session.reader;
  S.readerId = reader.id;
  S.languages = new Set(reader.languages);
  S.topics = new Set(reader.stated);
  S.saved = session.saved || [];
  S.tally = { like: 0, pass: 0, skip: 0, save: 0, ...(session.tally || {}) };
  S.hintSeen = true;
  renderLearning(reader);
  renderTally();
  $("#welcome").hidden = true;
  $("#deck-screen").hidden = false;
  setStatus("Welcome back. Picking up where you left off…");
  announce("Welcome back. Your feed is as you left it.");
  try {
    await refill();
    await advance();
  } catch (error) {
    setStatus(`Could not load your feed: ${error.message}. Reload to try again.`);
  }
}

/* ------------------------------------------------------------------ */
/* Ranking and images                                                  */
/* ------------------------------------------------------------------ */

function loadImage(item) {
  if (!S.images.has(item.id)) {
    S.images.set(item.id, new Promise((resolve, reject) => {
      const img = new Image();
      img.decoding = "async";
      const timer = setTimeout(() => reject(new Error("timeout")), 12000);
      img.onload = () => { clearTimeout(timer); S.loaded.add(item.id); resolve(img); };
      img.onerror = () => { clearTimeout(timer); S.broken.add(item.id); reject(new Error("broken")); };
      img.src = item.image_url;
    }));
    S.images.get(item.id).catch(() => {});
  }
  return S.images.get(item.id);
}

const candidates = () => S.ranking.filter((it) => !S.shown.has(it.id) && !S.broken.has(it.id) && it.image_url);

/* Log swipes (if any) and get the next cards, ranked with those swipes counted:
   one round trip. Rankings that come back out of order are dropped. */
async function refill(events = []) {
  const seq = ++S.seq;
  const data = await api(`/api/readers/${encodeURIComponent(S.readerId)}/deck`, {
    method: "POST",
    body: { events, k: BATCH, break_from_habits: S.breakMode },
  });
  if (seq !== S.seq) return; // a newer ranking is already on its way
  S.ranking = data.items;
  renderLearning(data.reader);
  candidates().slice(0, PRELOAD).forEach(loadImage);
}

/* The next card: the highest-ranked new story whose image is ready, looking at
   the top three first. If none of those is ready yet, give the top story a
   moment, then take any ready story further down rather than keep the reader waiting. */
async function nextItem() {
  for (let round = 0; round < 4; round++) {
    let list = candidates();
    if (!list.length) {
      await refill();
      list = candidates();
      if (!list.length) return null;
    }
    const ready = list.slice(0, 3).find((it) => S.loaded.has(it.id));
    if (ready) return ready;
    const head = list[0];
    const loaded = await Promise.race([loadImage(head).then(() => true, () => false), sleep(800).then(() => null)]);
    if (loaded) return head;
    const any = candidates().find((it) => S.loaded.has(it.id));
    if (any) return any;
    if (loaded === null && (await loadImage(head).then(() => true, () => false))) return head;
  }
  return null;
}

async function advance() {
  const status = setTimeout(() => setStatus("Ranking the next story…"), 350);
  const item = await nextItem();
  clearTimeout(status);
  if (!item) {
    S.current = null;
    showEmpty();
    return;
  }
  setStatus("");
  S.current = item;
  S.shown.add(item.id);
  showCard(item);
  candidates().slice(0, PRELOAD).forEach(loadImage);
}

function setStatus(text) { $("#deck-status").replaceChildren(text); }

function showEmpty() {
  setControls(false);
  $("#deck-status").replaceChildren(el("div", {},
    el("p", { text: "That's everything new for you right now. Fresh stories arrive every 15 minutes." }),
    el("button", { type: "button", class: "primary", style: "margin-top:1rem", onclick: askReset, text: "Reset demo" }),
  ));
}

/* ------------------------------------------------------------------ */
/* Cards                                                               */
/* ------------------------------------------------------------------ */

function showCard(item) {
  const card = $("#card-template").content.firstElementChild.cloneNode(true);
  if (item.language === "hindi") card.lang = "hi";
  $("img", card).src = item.image_url;
  const badges = $(".badges", card);
  if (item.categories[0]) badges.append(el("span", { class: "badge", text: item.categories[0].name }));
  if (item.discovery) badges.append(el("span", { class: "badge new", text: S.breakMode ? "Outside your usual" : "Something new" }));
  $(".card-meta", card).textContent = [item.source, age(item.age_hours)].filter(Boolean).join(", ");
  $(".card-title", card).textContent = item.title;
  $(".card-summary", card).textContent = item.summary || "";
  $(".card-why", card).textContent = item.reasons[0] || "";
  card.setAttribute("aria-label", `${item.title}. ${item.reasons[0] || ""}`);
  if (!reduceMotion) card.classList.add("entering");
  $("#deck .card")?.remove();
  $("#deck").append(card);
  fitCard(card);
  renderInsight(item);
  bindGestures(card, item);
  setControls(true);
  $("#undo").disabled = S.history.length === 0;
}

/* Show as much of the story as the card has room for: the summary gets every
   whole line left after the headline, and the headline itself gives way only
   on very short screens. */
function fitCard(card) {
  const body = $(".card-body", card);
  const title = $(".card-title", card);
  const summary = $(".card-summary", card);
  const fixed = [$(".card-meta", card), $(".card-why", card)];
  if (!body || !card.clientHeight) return;
  const style = getComputedStyle(body);
  const gap = parseFloat(style.rowGap) || 0;
  // The text may use up to 60% of the card (see .card-body); the photo fills the rest.
  const room = card.clientHeight * 0.6 - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom) - 2;
  summary.style.display = "";
  summary.style.webkitLineClamp = "none";
  const lineHeight = parseFloat(getComputedStyle(summary).lineHeight) || 22;
  for (const titleLines of [4, 3, 2]) {
    title.style.webkitLineClamp = String(titleLines);
    const used = fixed.reduce((sum, node) => sum + node.offsetHeight, 0) + title.offsetHeight + gap * 3;
    const lines = Math.min(Math.floor((room - used) / lineHeight), 8);
    if (summary.textContent && lines >= 1) {
      summary.style.webkitLineClamp = String(lines);
      return;
    }
    if (room - used >= 0) break; // headline fits; there is just no room (or text) for the summary
  }
  summary.style.display = "none";
}

function setControls(on) {
  for (const id of ["#btn-like", "#btn-pass", "#btn-skip", "#btn-save"]) $(id).disabled = !on;
}

const STAMP = { like: ".stamp-like", pass: ".stamp-pass", skip: ".stamp-skip" };
function stamps(card, values) {
  for (const [key, selector] of Object.entries(STAMP)) $(selector, card).style.opacity = values[key] || 0;
}

function bindGestures(card, item) {
  let start = null;
  const width = () => card.offsetWidth || 360;
  const height = () => card.offsetHeight || 560;

  card.addEventListener("pointerdown", (event) => {
    if (S.busy || event.button > 0) return;
    start = { x: event.clientX, y: event.clientY, t: performance.now(), dx: 0, dy: 0 };
    card.setPointerCapture(event.pointerId);
    card.classList.remove("settling", "entering");
    card.classList.add("dragging");
  });
  card.addEventListener("pointermove", (event) => {
    if (!start) return;
    start.dx = event.clientX - start.x;
    start.dy = event.clientY - start.y;
    const { dx, dy } = start;
    card.style.transform = `translate(${dx}px, ${Math.min(dy, 40)}px) rotate(${dx * 0.05}deg)`;
    const vertical = -dy > Math.abs(dx);
    stamps(card, {
      like: vertical ? 0 : Math.min(Math.max(dx / (width() * 0.25), 0), 1),
      pass: vertical ? 0 : Math.min(Math.max(-dx / (width() * 0.25), 0), 1),
      skip: vertical ? Math.min(-dy / (height() * 0.18), 1) : 0,
    });
  });
  const end = (event, cancelled) => {
    if (!start) return;
    const { dx, dy } = start;
    const elapsed = Math.max(performance.now() - start.t, 1);
    start = null;
    card.classList.remove("dragging");
    if (!cancelled && Math.hypot(dx, dy) < 8 && elapsed < 400) {
      card.style.transform = "";
      stamps(card, {});
      if (wideScreen.matches) $("#insight .read-link")?.click(); // details are already beside the card
      else openSheet(item);
      return;
    }
    const vx = dx / elapsed, vy = dy / elapsed;
    let action = null;
    if (!cancelled) {
      if (-dy > Math.abs(dx) && (-dy > height() * 0.18 || vy < -0.6)) action = "skip";
      else if (dx > width() * 0.28 || (vx > 0.6 && dx > 40)) action = "like";
      else if (dx < -width() * 0.28 || (vx < -0.6 && dx < -40)) action = "pass";
    }
    if (action) commit(action, { dx, dy });
    else {
      card.classList.add("settling");
      card.style.transform = "";
      stamps(card, {});
    }
  };
  card.addEventListener("pointerup", (event) => end(event, false));
  card.addEventListener("pointercancel", (event) => end(event, true));
}

const EVENTS = { like: "like", pass: "hide", skip: null, save: "save" };
const SAID = { like: "Liked", pass: "Not interested", skip: "Skipped", save: "Saved for later" };

async function commit(action, from = { dx: 0, dy: 0 }) {
  const item = S.current;
  const card = $("#deck .card");
  if (!item || !card || S.busy) return;
  S.busy = true;
  setControls(false);
  $("#undo").disabled = true;
  if (navigator.vibrate) try { navigator.vibrate(action === "like" ? 12 : 6); } catch { /* not allowed */ }

  // Fly the card off in the swipe's direction.
  const w = window.innerWidth;
  stamps(card, { [action]: 1 });
  card.classList.remove("settling", "entering", "dragging");
  card.classList.add("leaving");
  let target;
  if (action === "skip") target = `translate(${from.dx * 0.3}px, ${-window.innerHeight}px)`;
  else if (action === "save") {
    // Shrink into the save button.
    const c = card.getBoundingClientRect(), b = $("#btn-save").getBoundingClientRect();
    target = `translate(${b.left + b.width / 2 - (c.left + c.width / 2)}px, ${b.top + b.height / 2 - (c.top + c.height / 2)}px) scale(0.08)`;
  } else target = `translate(${(action === "like" ? 1 : -1) * w * 1.3}px, ${from.dy + 60}px) rotate(${action === "like" ? 22 : -22}deg)`;
  requestAnimationFrame(() => { card.style.transform = target; card.style.opacity = "0"; });
  const gone = sleep(reduceMotion ? 0 : 300).then(() => card.remove());

  S.tally[action] += 1;
  S.history.push({ item, action });
  if (action === "save") addSaved(item);
  renderTally();
  announce(`${SAID[action]}: ${item.title}`);

  const events = [{ article_id: item.id, action: "view" }];
  if (EVENTS[action]) events.push({ article_id: item.id, action: EVENTS[action] });
  const fresh = refill(events).catch(async (error) => {
    setStatus(`Lost the connection (${error.message}). Retrying…`);
    await sleep(1200);
    return refill(events).catch(() => {}); // fall back to the last ranking
  });
  // Wait for the card to fly off, and for the new ranking if it comes quickly.
  await Promise.all([gone, Promise.race([fresh, sleep(FRESH_WAIT_MS)])]);
  S.busy = false;
  await advance();
}

async function undo() {
  const last = S.history.pop();
  if (!last || S.busy) return;
  S.busy = true;
  const reader = encodeURIComponent(S.readerId);
  const actions = ["view", EVENTS[last.action]].filter(Boolean);
  try {
    for (const action of actions) {
      await api(`/api/readers/${reader}/events`, { method: "DELETE", body: { article_id: last.item.id, action } });
    }
  } catch { /* the card still comes back; the ranking may keep the old vote */ }
  S.tally[last.action] -= 1;
  if (last.action === "save") S.saved = S.saved.filter((it) => it.id !== last.item.id);
  renderTally();
  if (S.current) S.shown.delete(S.current.id); // it was on screen but never answered
  S.current = last.item;
  showCard(last.item);
  announce(`Undone: ${last.item.title}`);
  try { await refill(); } catch { /* keep the old ranking */ }
  S.busy = false;
}


function renderTally() {
  const { like, pass, skip, save } = S.tally;
  const seen = like + pass + skip + save;
  const parts = [`${like} liked`, `${pass} not for me`, `${skip} skipped`];
  if (save) parts.push(`${save} saved`);
  $("#tally").textContent = seen ? `${seen} seen: ${parts.join(", ")}` : "";
  $("#saved-count").textContent = S.saved.length ? ` (${S.saved.length})` : "";
  const toggle = $("#insight .save-toggle");
  if (toggle && S.current) {
    const on = S.saved.some((it) => it.id === S.current.id);
    toggle.setAttribute("aria-pressed", String(on));
    toggle.textContent = on ? "Saved" : "Save";
  }
}

/* ------------------------------------------------------------------ */
/* Saved stories                                                       */
/* ------------------------------------------------------------------ */

function addSaved(item) {
  if (!S.saved.some((it) => it.id === item.id)) S.saved.unshift(item);
}

async function saveStory(item, on) {
  const reader = encodeURIComponent(S.readerId);
  if (on) {
    addSaved(item);
    await api(`/api/readers/${reader}/events`, { method: "POST", body: { events: [{ article_id: item.id, action: "save" }] } });
  } else {
    S.saved = S.saved.filter((it) => it.id !== item.id);
    await api(`/api/readers/${reader}/events`, { method: "DELETE", body: { article_id: item.id, action: "save" } });
  }
  renderTally();
}

function readLink(item, label, extraClass = "") {
  return el("a", {
    class: `read-link ${extraClass}`.trim(), href: item.url, target: "_blank", rel: "noopener noreferrer",
    onclick: () => api(`/api/readers/${encodeURIComponent(S.readerId)}/events`, {
      method: "POST", body: { events: [{ article_id: item.id, action: "open" }] },
    }).catch(() => {}),
  }, label);
}

function openSaved() {
  toggleMenu(false);
  const list = el("ul", { class: "saved-list" });
  const draw = () => {
    list.replaceChildren(...S.saved.map((item) => el("li", { class: "saved-item", lang: item.language === "hindi" ? "hi" : null },
      el("img", { src: item.image_url, alt: "", loading: "lazy" }),
      el("div", {},
        readLink(item, item.title, "saved-title"),
        el("p", { class: "sheet-meta", text: [item.source, age(item.age_hours)].filter(Boolean).join(", ") }),
      ),
      el("button", {
        type: "button", class: "remove", "aria-label": `Remove ${item.title}`,
        onclick: () => { saveStory(item, false).catch(() => {}); draw(); },
      }, "Remove"),
    )));
    if (!S.saved.length) list.replaceChildren(el("li", { class: "saved-empty", text: "Nothing saved yet. Tap the bookmark on a card to keep a story here." }));
  };
  draw();
  showSheet(el("div", { class: "sheet-inner saved" }, el("h2", { id: "sheet-title", text: "Saved for later" }), list));
}

/* ------------------------------------------------------------------ */
/* A break from habits                                                 */
/* ------------------------------------------------------------------ */

async function setBreak(on) {
  if (S.busy || on === S.breakMode) return;
  S.breakMode = on;
  document.body.classList.toggle("on-break", on);
  $("#break").setAttribute("aria-pressed", String(on));
  $("#break").textContent = on ? "Back to my feed" : "Take a break";
  $("#learning-label").textContent = on ? "On a break: popular stories outside your usual reading" : "Fanlight thinks you like";
  $("#learning-list").hidden = on;
  announce(on ? "Taking a break from your usual reading" : "Back to your feed");
  // The card on screen was ranked for the other mode: put it back and deal a new one.
  if (S.current) S.shown.delete(S.current.id);
  S.ranking = [];
  S.busy = true;
  setControls(false);
  $("#deck .card")?.remove();
  setStatus(on ? "Finding something different…" : "Back to your stories…");
  try { await refill(); } catch { /* advance() retries */ }
  S.busy = false;
  await advance();
}

/* What the engine currently believes, straight from the ranking response. */
function renderLearning(reader) {
  const rows = (reader.interests?.categories || []).slice(0, 6);
  const avoided = (reader.interests?.avoided || []).slice(0, 3);
  const list = $("#learning-list");
  const next = new Map(rows.map((r) => [r.key, r.affinity]));
  const items = rows.map((r) => {
    const before = S.interests.get(r.key);
    const fresh = S.interests.size > 0 && (before === undefined || r.affinity - before > 0.04);
    return el("li", { class: fresh ? "fresh" : null, title: r.stated ? "You picked this" : "Learned from your swipes" },
      r.name, el("span", { class: "meter", "aria-hidden": "true" }, el("i", { style: `width:${Math.round(Math.min(r.affinity, 1) * 100)}%` })));
  });
  for (const a of avoided) items.push(el("li", { class: "down", title: "You passed on these" }, a.name));
  list.replaceChildren(...items);
  S.interests = next;
  markMore();
}

/* Fade the strip's end while there is more of it to scroll to. */
function markMore() {
  const list = $("#learning-list");
  list.classList.toggle("more", list.scrollLeft + list.clientWidth < list.scrollWidth - 2);
}

/* ------------------------------------------------------------------ */
/* Detail sheet                                                        */
/* ------------------------------------------------------------------ */

const SIGNAL_NAMES = { category: "Your topics", tags: "Topic tags", content: "Like what you liked", freshness: "Freshness", source: "Outlet", popularity: "Coverage" };

/* A story's details: what it is, how to read or save it, and why it was ranked
   here. The phone shows them in a sheet on tap; a desktop keeps them in the
   panel beside the card. */
function storyDetails(item, { image = true, titleId = null } = {}) {
  const contributions = Object.entries(item.contributions || {}).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const top = contributions[0]?.[1] || 1;
  return el("div", {},
    image ? el("img", { class: "sheet-image", src: item.image_url, alt: "" }) : null,
    el("div", { class: "sheet-inner", lang: item.language === "hindi" ? "hi" : null },
      el("p", { class: "sheet-meta", text: [item.categories[0]?.name, item.source, age(item.age_hours)].filter(Boolean).join(", ") }),
      el("h2", { id: titleId, text: item.title }),
      item.summary ? el("p", { class: "sheet-summary", text: item.summary }) : null,
      el("div", { class: "sheet-actions" },
        readLink(item, `Read it at ${item.source || "the publisher"}`, "primary"),
        el("button", {
          type: "button", class: "save-toggle", "aria-pressed": String(S.saved.some((it) => it.id === item.id)),
          onclick: (event) => {
            const button = event.currentTarget;
            const on = button.getAttribute("aria-pressed") !== "true";
            button.setAttribute("aria-pressed", String(on));
            button.textContent = on ? "Saved" : "Save";
            saveStory(item, on).catch(() => {});
          },
        }, S.saved.some((it) => it.id === item.id) ? "Saved" : "Save"),
      ),
      el("h3", { text: "Why it's here" }),
      el("ul", { class: "reasons" }, ...item.reasons.map((r) => el("li", { text: r }))),
      el("div", { class: "bars" }, ...contributions.map(([key, value]) => el("div", { class: "bar" },
        el("span", { text: SIGNAL_NAMES[key] || key }),
        el("span", { class: "bar-track" }, el("i", { style: `width:${Math.round((value / top) * 100)}%` })),
        el("output", { text: Math.round(value * 100) }),
      ))),
      el("p", { class: "sheet-meta", text: `Match ${item.match} of 100. Each bar is that signal's share of the score.` }),
    ),
  );
}

function openSheet(item) {
  showSheet(storyDetails(item, { titleId: "sheet-title" }));
}

/* Desktop: the details of the card on screen sit beside it, so a click is not needed to see them. */
const wideScreen = window.matchMedia("(min-width: 900px) and (min-height: 560px)");
function renderInsight(item) {
  const panel = $("#insight-body");
  if (!panel) return;
  panel.replaceChildren(item ? storyDetails(item, { image: false }) : el("p", { class: "sheet-meta", text: "" }));
}

function showSheet(content) {
  $("#sheet-body").replaceChildren(content);
  const sheet = $("#sheet");
  sheet.classList.remove("closing");
  sheet.style.transform = "";
  sheet.style.transition = "";
  sheet.style.animation = "";
  sheet.scrollTop = 0;
  sheet.hidden = false;
  $("#sheet-scrim").style.opacity = "";
  $("#sheet-scrim").hidden = false;
  $("#sheet-close").focus({ preventScroll: true });
}

/* Slide the sheet away. `from` is where a pull left it (px), `speed` its
   downward velocity (px/ms), so a flick finishes as fast as it was thrown. */
function closeSheet(from = 0, speed = 0) {
  const sheet = $("#sheet");
  if (sheet.hidden || sheet.classList.contains("closing")) return;
  const scrim = $("#sheet-scrim");
  const ms = reduceMotion ? 1 : window.Fanlight.closeDuration(Math.max(sheet.offsetHeight - from, 0), speed);
  sheet.style.setProperty("--close-ms", `${ms}ms`);
  sheet.classList.add("closing");
  requestAnimationFrame(() => {
    sheet.style.transform = `translateY(${sheet.offsetHeight + 40}px)`;
    scrim.style.opacity = "0";
  });
  setTimeout(() => {
    sheet.hidden = true;
    scrim.hidden = true;
    sheet.classList.remove("closing");
    sheet.style.transform = "";
    scrim.style.opacity = "";
    $("#deck .card")?.focus({ preventScroll: true });
  }, ms + 20);
}

/* ------------------------------------------------------------------ */
/* Hint, menu, restart                                                 */
/* ------------------------------------------------------------------ */

function showHint() {
  $("#hint").hidden = false;
  $("#hint-ok").focus();
}
function hideHint() {
  S.hintSeen = true;
  $("#hint").hidden = true;
}

function toggleMenu(open = $("#menu").hidden) {
  $("#menu").hidden = !open;
  $("#menu-button").setAttribute("aria-expanded", String(open));
}

/* Reset asks first: it deletes the reader for good. */
function askReset() {
  toggleMenu(false);
  const dialog = $("#reset-dialog");
  if (typeof dialog.showModal !== "function") { restart(); return; } // very old browsers
  dialog.returnValue = "";
  dialog.showModal();
}

async function restart() {
  toggleMenu(false);
  // Forget this browser's reader on the server, and its cookie.
  await api("/api/demo/session", { method: "DELETE" }).catch(() => {});
  S.hintSeen = false;
  Object.assign(S, {
    readerId: null, ranking: [], shown: new Set(), current: null, history: [],
    tally: { like: 0, pass: 0, skip: 0, save: 0 }, saved: [], interests: new Map(), busy: false, seq: S.seq + 1,
  });
  if (S.breakMode) {
    S.breakMode = false;
    document.body.classList.remove("on-break");
    $("#break").setAttribute("aria-pressed", "false");
    $("#break").textContent = "Take a break";
    $("#learning-label").textContent = "Fanlight thinks you like";
    $("#learning-list").hidden = false;
  }
  S.topics.clear();
  S.languages = new Set(["english"]);
  $("#deck .card")?.remove();
  setStatus("");
  renderTally();
  $("#learning-list").replaceChildren();
  $("#deck-screen").hidden = true;
  $("#welcome").hidden = false;
  renderSetup();
  window.scrollTo(0, 0);
}

/* Leaving keeps the reader: opening the demo again picks up where it was. */
function exitDemo(event) {
  event.preventDefault();
  setFlag(false);
  window.location.href = "/";
}

/* ------------------------------------------------------------------ */
/* Wiring                                                              */
/* ------------------------------------------------------------------ */

function wire() {
  $("#setup").addEventListener("submit", start);
  $("#btn-like").addEventListener("click", () => commit("like"));
  $("#btn-pass").addEventListener("click", () => commit("pass"));
  $("#btn-skip").addEventListener("click", () => commit("skip"));
  $("#undo").addEventListener("click", undo);
  $("#hint-ok").addEventListener("click", hideHint);
  $("#menu-button").addEventListener("click", () => toggleMenu());
  $("#restart").addEventListener("click", askReset);
  $("#reset").addEventListener("click", askReset);
  $("#learning-list").addEventListener("scroll", markMore, { passive: true });
  $("#reset-dialog").addEventListener("close", () => {
    if ($("#reset-dialog").returnValue === "reset") restart();
  });
  $("#exit-demo").addEventListener("click", exitDemo);
  $("#exit-welcome").addEventListener("click", exitDemo);
  $("#sheet-close").addEventListener("click", () => closeSheet());
  $("#sheet-scrim").addEventListener("click", () => closeSheet());
  window.Fanlight.pullToClose($("#sheet"), { scrim: $("#sheet-scrim"), onClose: closeSheet });
  $("#btn-save").addEventListener("click", () => commit("save"));
  $("#break").addEventListener("click", () => setBreak(!S.breakMode));
  $("#open-saved").addEventListener("click", openSaved);
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => { const card = $("#deck .card:not(.leaving)"); if (card) fitCard(card); markMore(); }, 120);
  });
  document.addEventListener("click", (event) => {
    if (!$("#menu").hidden && !event.target.closest("#menu, #menu-button")) toggleMenu(false);
  });

  // Keyboard and mouse wheel, for demos on a laptop.
  document.addEventListener("keydown", (event) => {
    if ($("#reset-dialog").open) return; // the dialog handles its own keys
    if (event.key === "Escape") { if (!$("#sheet").hidden) closeSheet(); else if (!$("#hint").hidden) hideHint(); else toggleMenu(false); return; }
    if ($("#deck-screen").hidden || !$("#sheet").hidden || !$("#hint").hidden || event.target.closest("input, a")) return;
    if (event.key === "Enter" && event.target.closest("button")) return;
    const keys = { ArrowRight: "like", ArrowLeft: "pass", ArrowUp: "skip", ArrowDown: "skip", s: "save" };
    if (keys[event.key]) { event.preventDefault(); commit(keys[event.key]); }
    else if (event.key === "Enter" && S.current) {
      if (wideScreen.matches) $("#insight .read-link")?.click();
      else openSheet(S.current);
    }
    else if (event.key === "Backspace") undo();
  });
  let wheelLock = 0;
  $("#deck").addEventListener("wheel", (event) => {
    event.preventDefault();
    if (Math.abs(event.deltaY) < 30 || performance.now() < wheelLock) return;
    wheelLock = performance.now() + 700;
    if (event.deltaY > 0) commit("skip");
  }, { passive: false });
}

async function init() {
  setFlag(true); // opening the demo turns demo mode on until it is exited
  try { sessionStorage.removeItem("fanlight:demo-reader"); } catch { /* storage off */ } // pre-cookie versions
  drawSunrise();
  wire();
  await loadMeta();
  let session = null;
  try { session = await api("/api/demo/session"); } catch { /* treat as a first visit */ }
  if (session?.reader) await resume(session);
  else renderSetup();
}

init();
