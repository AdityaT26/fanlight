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
  tally: { like: 0, pass: 0, skip: 0 },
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
    try { detail = (await response.json()).detail || detail; } catch { /* not JSON */ }
    throw new Error(detail);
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
      return;
    } catch {
      $("#setup-note").textContent = attempt < 2 ? "Connecting to the newsroom…" : "The server is waking up. This can take up to a minute.";
      await sleep(Math.min(1500 + attempt * 500, 4000));
    }
  }
}

async function start(event) {
  event.preventDefault();
  if (!S.topics.size || S.busy) return;
  S.busy = true;
  $("#start").disabled = true;
  $("#start").textContent = "Setting up your feed…";
  try {
    const reader = await api("/api/readers", {
      method: "POST",
      body: { name: "Demo reader", languages: [...S.languages], categories: [...S.topics] },
    });
    S.readerId = reader.id;
    remember(reader.id);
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

/* The demo reader is thrown away when the next demo starts. */
function remember(id) {
  try { sessionStorage.setItem("fanlight:demo-reader", id); } catch { /* storage off */ }
}
function forgetPrevious() {
  let id = null;
  try { id = sessionStorage.getItem("fanlight:demo-reader"); sessionStorage.removeItem("fanlight:demo-reader"); } catch { /* storage off */ }
  if (id) api(`/api/readers/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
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
    body: { events, k: BATCH },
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
    el("button", { type: "button", class: "primary", style: "margin-top:1rem", onclick: restart, text: "Start over" }),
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
  if (item.discovery) badges.append(el("span", { class: "badge new", text: "Something new" }));
  $(".card-meta", card).textContent = [item.source, age(item.age_hours)].filter(Boolean).join(", ");
  $(".card-title", card).textContent = item.title;
  $(".card-summary", card).textContent = item.summary || "";
  $(".card-why", card).textContent = item.reasons[0] || "";
  card.setAttribute("aria-label", `${item.title}. ${item.reasons[0] || ""}`);
  if (!reduceMotion) card.classList.add("entering");
  $("#deck .card")?.remove();
  $("#deck").append(card);
  bindGestures(card, item);
  setControls(true);
  $("#undo").disabled = S.history.length === 0;
}

function setControls(on) {
  for (const id of ["#btn-like", "#btn-pass", "#btn-skip"]) $(id).disabled = !on;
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
      openSheet(item);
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

const EVENTS = { like: "like", pass: "hide", skip: null };
const SAID = { like: "Liked", pass: "Not interested", skip: "Skipped" };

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
  const target = action === "skip"
    ? `translate(${from.dx * 0.3}px, ${-window.innerHeight}px)`
    : `translate(${(action === "like" ? 1 : -1) * w * 1.3}px, ${from.dy + 60}px) rotate(${action === "like" ? 22 : -22}deg)`;
  requestAnimationFrame(() => { card.style.transform = target; card.style.opacity = "0"; });
  const gone = sleep(reduceMotion ? 0 : 300).then(() => card.remove());

  S.tally[action] += 1;
  S.history.push({ item, action });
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
  renderTally();
  if (S.current) S.shown.delete(S.current.id); // it was on screen but never answered
  S.current = last.item;
  showCard(last.item);
  announce(`Undone: ${last.item.title}`);
  try { await refill(); } catch { /* keep the old ranking */ }
  S.busy = false;
}


function renderTally() {
  const { like, pass, skip } = S.tally;
  const seen = like + pass + skip;
  $("#tally").textContent = seen ? `${seen} seen: ${like} liked, ${pass} not for me, ${skip} skipped` : "";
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
}

/* ------------------------------------------------------------------ */
/* Detail sheet                                                        */
/* ------------------------------------------------------------------ */

const SIGNAL_NAMES = { category: "Your topics", tags: "Topic tags", content: "Like what you liked", freshness: "Freshness", source: "Outlet", popularity: "Coverage" };

function openSheet(item) {
  const contributions = Object.entries(item.contributions || {}).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const top = contributions[0]?.[1] || 1;
  const body = el("div", {},
    el("img", { class: "sheet-image", src: item.image_url, alt: "" }),
    el("div", { class: "sheet-inner", lang: item.language === "hindi" ? "hi" : null },
      el("p", { class: "sheet-meta", text: [item.categories[0]?.name, item.source, age(item.age_hours)].filter(Boolean).join(", ") }),
      el("h2", { id: "sheet-title", text: item.title }),
      item.summary ? el("p", { class: "sheet-summary", text: item.summary }) : null,
      el("a", {
        class: "primary read-link", href: item.url, target: "_blank", rel: "noopener noreferrer",
        onclick: () => api(`/api/readers/${encodeURIComponent(S.readerId)}/events`, {
          method: "POST", body: { events: [{ article_id: item.id, action: "open" }] },
        }).catch(() => {}),
      }, `Read it at ${item.source || "the publisher"}`),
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
  $("#sheet-body").replaceChildren(body);
  const sheet = $("#sheet");
  sheet.classList.remove("closing", "settling", "dragging");
  sheet.style.transform = "";
  sheet.scrollTop = 0;
  sheet.hidden = false;
  $("#sheet-scrim").style.opacity = "";
  $("#sheet-scrim").hidden = false;
  $("#sheet-close").focus({ preventScroll: true });
}

/* Slide the sheet away. `from` is where a drag left it (px), `speed` its
   downward velocity (px/ms), so a flick finishes as fast as it was thrown. */
function closeSheet(from = 0, speed = 0) {
  const sheet = $("#sheet");
  if (sheet.hidden || sheet.classList.contains("closing")) return;
  const scrim = $("#sheet-scrim");
  const distance = Math.max(sheet.offsetHeight - from, 0);
  const ms = reduceMotion ? 1 : Math.round(Math.min(Math.max(distance / Math.max(speed, 1.6), 140), 280));
  sheet.style.setProperty("--close-ms", `${ms}ms`);
  sheet.classList.remove("dragging", "settling");
  sheet.classList.add("closing");
  scrim.classList.remove("dragging");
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

/* Pull down to close. The pull starts whenever the finger moves down while the
   sheet is scrolled to the top, also partway through a scroll that has just
   reached the top, so it feels like scrolling past the top. Released far
   enough, or flicked, it closes; otherwise it springs back. */
const PULL = { distance: 0.22, minDistance: 90, flick: 0.5, flickDistance: 24 };

function bindSheetPull() {
  const sheet = $("#sheet");
  const scrim = $("#sheet-scrim");
  let touch = null;

  const offsetFor = (pulled) => {
    // 1:1 under the finger, easing off a little past a third of the sheet so it feels weighted.
    const knee = sheet.offsetHeight * 0.35;
    return pulled <= knee ? pulled : knee + (pulled - knee) * 0.75;
  };

  sheet.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 1 || sheet.classList.contains("closing")) { touch = null; return; }
    const y = event.touches[0].clientY;
    touch = { origin: null, lastY: y, lastT: performance.now(), velocity: 0, offset: 0 };
  }, { passive: true });

  sheet.addEventListener("touchmove", (event) => {
    if (!touch || event.touches.length !== 1) return;
    const y = event.touches[0].clientY;
    const now = performance.now();
    const dt = Math.max(now - touch.lastT, 1);
    const step = y - touch.lastY;
    if (touch.origin === null) {
      // Not pulling yet: only start when moving down with the content at the top.
      if (step > 0 && sheet.scrollTop <= 0) {
        touch.origin = y - Math.max(step, 0);
        sheet.classList.remove("settling");
        sheet.classList.add("dragging");
        scrim.classList.add("dragging");
      } else {
        touch.lastY = y; touch.lastT = now;
        return;
      }
    }
    event.preventDefault(); // the sheet moves instead of the content
    touch.velocity = 0.7 * (step / dt) + 0.3 * touch.velocity;
    touch.lastY = y; touch.lastT = now;
    touch.offset = offsetFor(Math.max(y - touch.origin, 0));
    sheet.style.transform = `translateY(${touch.offset}px)`;
    scrim.style.opacity = String(1 - Math.min(touch.offset / sheet.offsetHeight, 1) * 0.85);
  }, { passive: false });

  const release = () => {
    if (!touch) return;
    const { origin, offset } = touch;
    // A finger that stopped before lifting has no flick left in it.
    const velocity = performance.now() - touch.lastT > 80 ? 0 : touch.velocity;
    touch = null;
    if (origin === null) return;
    sheet.classList.remove("dragging");
    scrim.classList.remove("dragging");
    const far = offset > Math.max(PULL.minDistance, sheet.offsetHeight * PULL.distance);
    const flicked = velocity > PULL.flick && offset > PULL.flickDistance;
    if (far || flicked) {
      closeSheet(offset, velocity);
    } else {
      sheet.classList.add("settling");
      sheet.style.transform = "translateY(0px)";
      scrim.style.opacity = "";
      setTimeout(() => sheet.classList.remove("settling"), 340);
    }
  };
  sheet.addEventListener("touchend", release);
  sheet.addEventListener("touchcancel", release);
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

async function restart() {
  toggleMenu(false);
  const old = S.readerId;
  if (old) api(`/api/readers/${encodeURIComponent(old)}`, { method: "DELETE" }).catch(() => {});
  try { sessionStorage.removeItem("fanlight:demo-reader"); } catch { /* storage off */ }
  Object.assign(S, {
    readerId: null, ranking: [], shown: new Set(), current: null, history: [],
    tally: { like: 0, pass: 0, skip: 0 }, interests: new Map(), busy: false, seq: S.seq + 1,
  });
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

function exitDemo(event) {
  event.preventDefault();
  setFlag(false);
  if (S.readerId) api(`/api/readers/${encodeURIComponent(S.readerId)}`, { method: "DELETE" }).catch(() => {});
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
  $("#restart").addEventListener("click", restart);
  $("#exit-demo").addEventListener("click", exitDemo);
  $("#exit-welcome").addEventListener("click", exitDemo);
  $("#sheet-close").addEventListener("click", () => closeSheet());
  $("#sheet-scrim").addEventListener("click", () => closeSheet());
  bindSheetPull();
  document.addEventListener("click", (event) => {
    if (!$("#menu").hidden && !event.target.closest("#menu, #menu-button")) toggleMenu(false);
  });

  // Keyboard and mouse wheel, for demos on a laptop.
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { if (!$("#sheet").hidden) closeSheet(); else if (!$("#hint").hidden) hideHint(); else toggleMenu(false); return; }
    if ($("#deck-screen").hidden || !$("#sheet").hidden || !$("#hint").hidden || event.target.closest("input, a")) return;
    if (event.key === "Enter" && event.target.closest("button")) return;
    const keys = { ArrowRight: "like", ArrowLeft: "pass", ArrowUp: "skip", ArrowDown: "skip" };
    if (keys[event.key]) { event.preventDefault(); commit(keys[event.key]); }
    else if (event.key === "Enter" && S.current) openSheet(S.current);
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
  forgetPrevious();
  drawSunrise();
  wire();
  await loadMeta();
  renderSetup();
}

init();
