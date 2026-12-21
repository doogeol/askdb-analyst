// The listing of a sidebar tree and its changes, the same way for 대화, 위키 and 대시보드 (no page here).
//
// Every change (delete, move, rename, create; one item or many) goes through `change`: the tree takes it out at once
// (`optimistic`), the server does it (`run`), a failure puts the tree back (the undo `optimistic` gave), and the caller
// reads the listing again either way. A listing asked for before a change ended may still hold what the change took
// away: `accept` refuses it, so that a periodic refresh never brings a deleted item back.

export function createListing() {
  let seq = 0;      // tickets: one for every listing asked for, one at the end of every change
  let applied = 0;  // the ticket of the listing shown now
  let fence = 0;    // the ticket at the end of the last change: listings asked before it are old
  let changing = 0; // changes on their way
  return {
    // A ticket for a listing that is about to be asked for.
    ask: () => ++seq,
    // May the listing of `ticket` be shown? (Never while a change is on its way, never one older than a change or than
    // the listing shown.) Taking it makes it the one shown.
    accept(ticket) {
      if (changing > 0 || ticket <= fence || ticket < applied) return false;
      applied = ticket;
      return true;
    },
    get changing() { return changing > 0; },
    // `optimistic()` changes the tree now and gives back a function that undoes it (or nothing); `run()` is the
    // request. The result of `run` is given back; its error is thrown after the undo.
    async change({ optimistic, run }) {
      changing += 1;
      let undo = null;
      try {
        undo = optimistic ? optimistic() : null;
        return await run();
      } catch (error) {
        if (typeof undo === "function") undo();
        throw error;
      } finally {
        changing -= 1;
        fence = ++seq;
      }
    },
  };
}

// --- taking items out of a listing, by id or by path ---------------------------------------------------------------

export const within = (path, folder) => path === folder || String(path).startsWith(`${folder}/`);

// The items of `list` that are not gone; `keyOf(item)` is its id.
export const withoutIds = (list, gone, keyOf = (item) => item.id) => {
  const out = new Set(gone);
  return list.filter((item) => !out.has(keyOf(item)));
};

// The items of `list` whose path is not one of `gone` nor inside one of them (a deleted folder takes what is in it).
export const withoutPaths = (list, gone, pathOf = (item) => item.path) =>
  list.filter((item) => !gone.some((path) => within(pathOf(item), path)));

// The ids of `nodes` (with `parent`) that go with `ids`: each one and everything below it.
export function subtreeIds(nodes, ids, parentOf = (node) => node.parent ?? null) {
  const kids = new Map();
  for (const node of nodes) {
    const up = parentOf(node);
    if (!kids.has(up)) kids.set(up, []);
    kids.get(up).push(node.id);
  }
  const out = new Set();
  const walk = (id) => {
    if (out.has(id)) return;
    out.add(id);
    for (const kid of kids.get(id) || []) walk(kid);
  };
  for (const id of ids) walk(id);
  return out;
}

// What a bulk delete said, for one line: { done, failed, reasons } (reasons: the distinct error texts, first first).
// `gone` (code "not_found") counts as done: it is not in the tree either way.
export function tally(result, total) {
  const failed = (result?.failed || []).filter((f) => f.code !== "not_found");
  const reasons = [...new Set(failed.map((f) => f.error).filter(Boolean))];
  return { done: Math.max(0, total - failed.length), failed: failed.length, reasons };
}

// Splits `list` into pieces of at most `size` (a request takes at most that many).
export const chunks = (list, size) => Array.from({ length: Math.ceil(list.length / size) }, (_, i) => list.slice(i * size, (i + 1) * size));
