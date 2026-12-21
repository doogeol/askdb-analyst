// 화면 설정 (ui.json in the account folder, askdb/account.py): the server's copy wins, and this browser's
// localStorage is only its cache. A browser's storage belongs to an address and port (and the desktop
// app's to its own profile), so a new port or window used to start from nothing; the server's copy does
// not. The first page that finds the server without one sends its own, once (`first`: another page that
// got there first keeps its copy).
const URL = "/api/ui";
export const KEYS = ["askdb.mode", "askdb.theme", "askdb.ui"];
const WAIT = 3000;  // ms the first look may take before the page goes on with its cache
const isMap = (value) => !!value && typeof value === "object" && !Array.isArray(value);

let timer = null;
let latest = null;  // () => the preferences now, for the next send
let enabled = false;  // only after the first look: a page that never reached the server sends nothing over it

function readLocal() {
  const out = {};
  for (const key of KEYS) {
    let text = null;
    try {
      text = localStorage.getItem(key);
    } catch {
      return out;
    }
    if (text === null) continue;
    if (key === "askdb.ui") {
      try {
        const value = JSON.parse(text);
        if (isMap(value)) out[key] = value;
      } catch {
        // a damaged cache is no preference
      }
    } else {
      out[key] = text;
    }
  }
  return out;
}

function writeLocal(prefs) {
  for (const key of KEYS) {
    const value = prefs[key];
    try {
      if (value === undefined || value === null) localStorage.removeItem(key);
      else localStorage.setItem(key, key === "askdb.ui" ? JSON.stringify(value) : String(value));
    } catch {
      return;  // storage is off: the page keeps them in memory (app.js)
    }
  }
}

async function send(method, body) {
  const options = { method, headers: { "Content-Type": "application/json" } };
  if (body) {
    options.body = JSON.stringify(body);
    // Keep small writes alive across reloads, including a write already in flight.
    options.keepalive = new Blob([options.body]).size < 60 * 1024;
  }
  const response = await fetch(URL, method === "GET" ? { method } : options);
  const reply = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(reply.error || `HTTP ${response.status}`), { status: response.status });
  return reply;
}

// The preferences to use now: the server's (also written to the cache), else the cache's own after it was
// sent once. Null when the server could not be asked: the page goes on with its cache.
export async function sync() {
  let reply;
  try {
    reply = await Promise.race([send("GET"), new Promise((_, no) => setTimeout(() => no(new Error("wait")), WAIT))]);
  } catch {
    return null;
  }
  enabled = true;
  if (isMap(reply.prefs)) {
    writeLocal(reply.prefs);
    return reply.prefs;
  }
  const mine = readLocal();
  if (!Object.keys(mine).length) return mine;
  try {
    const kept = await send("PUT", { prefs: mine, first: true });
    if (isMap(kept.prefs)) {
      writeLocal(kept.prefs);
      return kept.prefs;
    }
  } catch {
    // The server refused or is gone: the cache stays as it was, and is sent again at the next change.
  }
  return mine;
}

function flush() {
  if (timer === null || !enabled) return;
  clearTimeout(timer);
  timer = null;
  send("PUT", { prefs: latest() }).catch(() => {
    // Kept in the cache; the next change sends them again.
  });
}

// A hidden page can be frozen or replaced before a queued write runs. Only flush a pending
// change so an idle window cannot overwrite a newer preference saved by another window.
window.addEventListener("pagehide", flush);
document.addEventListener("visibilitychange", () => { if (document.hidden) flush(); });

// A preference changed: send them all a moment later (one request for a burst of changes).
export function changed(now) {
  latest = now;
  if (!enabled) return;
  clearTimeout(timer);
  timer = setTimeout(flush, 400);
}
