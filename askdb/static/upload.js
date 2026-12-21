// Adding files to a bundle from the browser (design §3): the pickers, the folder walk of a drop,
// pasting, and the queue that sends one file per request.
import { h, icon, fill, btn, callout, num, openDialog, summary as chevSummary } from "./ui.js";

const AT_ONCE = 4;
const MAX_DROP = 2000, MAX_FILE = 50_000_000, MAX_ZIP = 200_000_000;  // as uploads.py
// The folders the server refuses (ingest.SKIP_DIRS): not walked, so that they do not use up the 2 000.
const SKIPPED = new Set([".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
  "target", ".next", ".cache", ".tmp", ".ssh", ".aws", ".gnupg", "$recycle.bin", "system volume information"]);
const SHOWN = 500;  // refusals listed
const STAGED = 100;  // staged files listed before "… 외 n개"
const REFUSED = 20;  // refused items listed in the picker
const TOO_MANY = `한 번에 ${num(MAX_DROP)}개까지 올릴 수 있습니다. 나눠서 올려 주세요.`;

// The bundle that holds what is attached in a chat (design §10), and how it is named on screen.
export const ATTACHMENTS = "attachments";
export const shownName = (name) => (name === ATTACHMENTS ? "첨부" : name);

// What the optional packages would read, as /api/status says; null when it says nothing is missing.
export function missingFormats(status) {
  const missing = [["pdf", "PDF", "pypdf"], ["hwp", "한글(hwp)", "olefile"]]
    .filter(([key]) => status?.formats?.[key] === false);
  return missing.length ? missing.map(([, word, pack]) => `이 컴퓨터에는 ${word} 파일을 읽는 패키지(${pack})가 `
    + "설치되어 있지 않습니다. 파일은 저장되지만 내용은 읽지 못합니다. 설치는 관리자 승인이 필요합니다.") : null;
}

// One file attached in a chat. The server makes the bundle on the first one. Resolves to
// {stored, refused}; throws with `status` and `code` when the request itself is refused.
export async function attach(base, file, signal) {
  let response;
  try {
    response = await fetch(`${base}/sources/${ATTACHMENTS}/files`, { method: "POST", body: file, signal,
      headers: { "Content-Type": "application/octet-stream", "X-Askdb-Path": encodeURIComponent(file.name || "파일"),
        "X-Askdb-Chat": "1" } });
  } catch {
    throw new Error("보내지 못했습니다");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(data.error || `HTTP ${response.status}`), { status: response.status, code: data.code });
  }
  return data;
}

export function bytes(n) {
  if (n < 1000) return `${num(n)}B`;
  const [value, unit] = n < 1e6 ? [n / 1e3, "KB"] : n < 1e9 ? [n / 1e6, "MB"] : [n / 1e9, "GB"];
  return `${num(Math.round(value * 10) / 10)}${unit}`;
}

// --- what to send -------------------------------------------------------------------------------

const skippedDir = (name) => {
  const low = name.toLowerCase();
  return SKIPPED.has(low) || low.startsWith(".git");
};

// {items: [{path, file}], refused: [{path, reason}]}; throws when there are too many.
function gather() {
  const items = [], refused = [], skipped = new Set();
  return {
    items, refused,
    skip(path) {
      if (!skipped.has(path)) refused.push({ path: `${path}/`, reason: "올리지 않는 폴더입니다" });
      skipped.add(path);
    },
    add(path, file) {
      if (path.split("/").pop() === ".DS_Store") return;
      if (items.length >= MAX_DROP) throw new Error(TOO_MANY);
      items.push({ path, file });
    },
  };
}

// The files of a picker; a folder picker gives each its path from the chosen folder.
function fromList(files) {
  const found = gather();
  for (const file of files) {
    const path = file.webkitRelativePath || file.name;
    const parts = path.split("/");
    const at = parts.slice(0, -1).findIndex(skippedDir);
    if (at >= 0) found.skip(parts.slice(0, at + 1).join("/"));
    else found.add(path, file);
  }
  return found;
}

// The files and folders of a drop. Must be called inside the drop event: the entries are taken
// from the transfer before the first await.
export function fromDrop(transfer) {
  const entries = [...(transfer.items || [])].filter((i) => i.kind === "file").map((i) => i.webkitGetAsEntry?.());
  const plain = [...transfer.files];
  if (!entries.length || entries.some((e) => !e)) return Promise.resolve().then(() => fromList(plain));
  const found = gather();
  const walk = async (entry, path) => {
    try {
      if (entry.isFile) {
        found.add(path, await new Promise((done, failed) => entry.file(done, failed)));
        return;
      }
      if (skippedDir(entry.name)) { found.skip(path); return; }
      const reader = entry.createReader();
      for (;;) {  // a folder is read in batches until an empty one
        const batch = await new Promise((done, failed) => reader.readEntries(done, failed));
        if (!batch.length) return;
        for (const child of batch) await walk(child, `${path}/${child.name}`);
      }
    } catch (error) {
      if (error.message === TOO_MANY) throw error;
      found.refused.push({ path, reason: "읽지 못했습니다" });
    }
  };
  return (async () => {
    for (const entry of entries) await walk(entry, entry.name);
    return found;
  })();
}

const hasFiles = (e) => !!e.dataTransfer?.types.includes("Files");

// `element` takes dropped files and folders; `take(transfer)` is called inside the drop event.
export function dropZone(element, take) {
  const over = (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
    element.classList.add("updrop");
  };
  element.addEventListener("dragenter", over);
  element.addEventListener("dragover", over);
  element.addEventListener("dragleave", (e) => {
    if (!element.contains(e.relatedTarget)) element.classList.remove("updrop");
  });
  element.addEventListener("drop", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    element.classList.remove("updrop");
    take(e.dataTransfer);
  });
}

// A file dropped beside a target would otherwise replace the app by the file.
for (const type of ["dragover", "drop"]) {
  addEventListener(type, (e) => {
    if (e.defaultPrevented || !hasFiles(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "none";
  });
}

// --- the picker ---------------------------------------------------------------------------------

// Files, a folder, a drop or pasted text, collected until the dialog is submitted.
export function picker({ paste = false, onError } = {}) {
  let chosen = new Map(), refused = [], reading = 0;
  const staged = h("div", { class: "upstaged", role: "status" });
  const name = h("input", { type: "text", id: "paste-name", maxlength: "240", autocomplete: "off", spellcheck: "false",
    placeholder: "예: OrderService.java", "data-key": "paste-name" });
  const content = h("textarea", { class: "input mono", id: "paste-text", rows: "8", spellcheck: "false", "data-key": "paste-text" });
  const pasteBox = h("div", { class: "stack", hidden: !paste },
    h("div", { class: "field" }, h("label", { for: "paste-name" }, "파일 이름"), name),
    h("div", { class: "field" }, h("label", { for: "paste-text" }, "내용"), content));

  // What is going up: one row per file (name · size · ×), then what was left out and why.
  const show = () => {
    const found = [...chosen.values()];
    const total = found.reduce((sum, item) => sum + item.file.size, 0);
    fill(staged, found.length > 0 && [
      h("div", { class: "row upsum" },
        h("p", { class: "grow small" }, h("b", null, `파일 ${num(found.length)}개`), ` · ${bytes(total)}`),
        btn("비우기", () => { chosen = new Map(); refused = []; show(); files.focus(); },
          { kind: "quiet small", attrs: { "data-key": "upload-clear" } })),
      h("ul", { class: "upfiles upstagedlist", "aria-label": "올릴 파일", "data-scroll": "upload-staged" },
        found.slice(0, STAGED).map((item) => h("li", null,
          h("span", { class: "grow mono", lang: "en", translate: "no" }, item.path),
          h("span", { class: "small muted num" }, bytes(item.file.size)),
          h("button", { type: "button", class: "btn quiet iconbtn small", "aria-label": `${item.path} 빼기`, "data-tip": "빼기",
            onclick: () => { chosen.delete(item.path); show(); files.focus(); } }, icon("x")))),
        found.length > STAGED && h("li", { class: "small muted" }, `… 외 ${num(found.length - STAGED)}개`))],
    refused.length > 0 && callout("warn", h("ul", { class: "uprefused" }, refused.slice(0, REFUSED).map((item) => h("li", null,
      h("span", { class: "mono", translate: "no" }, item.path), ` — ${item.reason}`)),
    refused.length > REFUSED && h("li", null, `… 외 ${num(refused.length - REFUSED)}개`)),
    { head: `올리지 않는 항목 ${num(refused.length)}개는 뺐습니다.` }),
    reading > 0 && h("p", { class: "help" }, "파일을 읽는 중…"));
  };
  const take = async (work) => {
    reading += 1;
    show();
    onError?.(null);
    try {
      const found = await work();
      const next = new Map(chosen);
      for (const item of found.items) next.set(item.path, item);
      if (next.size > MAX_DROP) throw new Error(TOO_MANY);
      chosen = next;
      refused = refused.concat(found.refused);
    } catch (error) {
      onError?.(error);
    } finally {
      reading -= 1;
      show();
    }
  };

  const input = (attrs) => h("input", { type: "file", hidden: true, ...attrs, onchange: (e) => {
    const list = [...e.target.files];
    e.target.value = "";
    take(async () => fromList(list));
  } });
  const fileInput = input({ multiple: true, "data-upload": "files" });
  const folderInput = input({ webkitdirectory: true, "data-upload": "folder" });
  const files = btn("파일 선택", () => fileInput.click(), { attrs: { "data-key": "upload-files" } });
  const pasting = btn("붙여넣기", () => {
    pasteBox.hidden = !pasteBox.hidden;
    pasting.setAttribute("aria-expanded", String(!pasteBox.hidden));
    if (!pasteBox.hidden) name.focus();
  }, { attrs: { "data-key": "upload-paste", "aria-expanded": String(paste) } });

  const node = h("div", { class: "stack picker" },
    h("div", { class: "upzone" },
      h("p", { class: "upzone-text" }, "파일이나 폴더를 끌어다 놓거나 고르세요."),
      h("div", { class: "row upzone-buttons" }, files,
        btn("폴더 선택", () => folderInput.click(), { attrs: { "data-key": "upload-folder" } }), pasting)),
    fileInput, folderInput, pasteBox, staged,
    h("p", { class: "help" }, `zip 파일은 풀어서 담습니다. 파일 하나는 50MB(zip 200MB), 한 번에 ${num(MAX_DROP)}개까지입니다.`));

  return {
    node,
    focus: () => (pasteBox.hidden ? files : name).focus(),
    drop: (transfer) => { const found = fromDrop(transfer); return take(() => found); },
    // What to send, the pasted text included. Throws with the reason when it cannot be sent yet.
    collect() {
      if (reading) throw new Error("파일을 읽는 중입니다. 잠시 뒤에 다시 누르세요.");
      const items = [...chosen.values()];
      const path = name.value.trim();
      if (!pasteBox.hidden && (path || content.value)) {
        if (!path) { name.focus(); throw new Error("붙여넣은 내용의 파일 이름을 입력하세요."); }
        if (!content.value) { content.focus(); throw new Error("붙여 넣을 내용을 입력하세요."); }
        items.push({ path, file: new Blob([content.value]) });
      }
      return { items, refused };
    },
  };
}

// "파일 추가" and "붙여넣기" of an existing bundle.
export function openUpload({ title, paste, onItems }) {
  let dialog = null;
  const pick = picker({ paste, onError: (error) => dialog?.setError(error) });
  const send = h("button", { type: "submit", class: "btn primary" }, "올리기");
  dialog = openDialog({
    title,
    body: pick.node,
    footer: [btn("취소", () => dialog.close()), send],
    onSubmit: () => {
      let found;
      try {
        found = pick.collect();
        if (!found.items.length && !found.refused.length) throw new Error("올릴 파일을 고르세요.");
      } catch (error) {
        dialog.setError(error);
        return;
      }
      dialog.close();
      onItems(found);
    },
  });
  dropZone(dialog.form, (transfer) => pick.drop(transfer));
  pick.focus();
}

// --- the queue ----------------------------------------------------------------------------------

const jobs = new Map();  // "base\nname" -> job

export const job = (base, name) => jobs.get(`${base}\n${name}`) || null;
export const uploading = (base) => [...jobs].some(([key, j]) => j.running && key.startsWith(`${base}\n`));

export function forget(base, name) {
  job(base, name)?.stop();
  jobs.delete(`${base}\n${name}`);
}

// Sends `items` into the bundle `name` of the project at `base`, 4 at a time; files given while
// it runs join the same count. `onDone(job)` is called when the queue is empty.
export function send({ base, name, items, refused = [], onDone, onDismiss }) {
  let current = job(base, name);
  if (!current?.running) {
    current = makeJob(base, name, () => { jobs.delete(`${base}\n${name}`); onDismiss?.(); });
    jobs.set(`${base}\n${name}`, current);
  }
  current.add(items, refused, onDone);
  return current;
}

function makeJob(base, name, dismiss) {
  const url = `${base}/sources/${encodeURIComponent(name)}/files`;
  const queue = [], abort = new AbortController();
  let active = 0, onDone = null;
  const self = { running: true, total: 0, done: 0, stored: 0, replaced: 0, duplicates: 0, refused: [], error: "" };

  const title = h("b", { class: "grow" });
  const bar = h("progress", { max: "1", value: "0", "aria-label": `${shownName(name)} 올리기 진행` });
  const result = h("p", { class: "small", role: "status" });
  const list = h("ul", { class: "uprefused" });
  const countText = h("span");
  const count = chevSummary(countText, { "data-key": `refused-${name}` });
  const details = h("details", { hidden: true }, count, list);
  const button = btn("중지", () => { if (self.running) self.stop(); else dismiss(); },
    { kind: "quiet small", attrs: { "data-key": `upload-stop-${name}` } });
  self.node = h("div", { class: "upjob" }, h("div", { class: "row" }, title, button), bar, result, details);

  const paint = () => {
    title.textContent = `${self.running ? "올리는 중" : self.error || abort.signal.aborted ? "올리기 중단" : "올리기 완료"} ${num(self.done)}/${num(self.total)}`;
    bar.max = Math.max(1, self.total);
    bar.value = self.running ? self.done : bar.max;
    bar.hidden = !self.running;
    button.textContent = self.running ? "중지" : "닫기";
    const parts = [!self.running && `저장 ${num(self.stored)}개`, self.replaced && `덮어씀 ${num(self.replaced)}개`,
      self.duplicates && `같은 파일 ${num(self.duplicates)}개`, self.refused.length && `거절 ${num(self.refused.length)}개`];
    const text = self.running ? "" : [self.error, parts.filter(Boolean).join(" · ")].filter(Boolean).join(" ");
    if (result.textContent !== text) result.textContent = text;
    details.hidden = !self.refused.length;
    countText.textContent = `거절된 항목 ${num(self.refused.length)}개`;
  };

  const refuse = (path, reason) => {
    self.refused.push({ path, reason });
    if (self.refused.length <= SHOWN) {
      list.append(h("li", null, h("span", { class: "mono", translate: "no" }, path), ` — ${reason}`));
    }
  };

  const halt = (message) => {
    self.error = message;
    queue.length = 0;
    abort.abort();
  };

  async function one({ path, file }) {
    const zip = !path.includes("/") && path.toLowerCase().endsWith(".zip");
    if (file.size > (zip ? MAX_ZIP : MAX_FILE)) { refuse(path, "파일이 너무 큽니다"); return; }
    let response;
    try {
      const headers = { "Content-Type": "application/octet-stream", "X-Askdb-Path": encodeURIComponent(path) };
      if (zip) headers["X-Askdb-Unpack"] = "zip";
      response = await fetch(url, { method: "POST", headers, body: file, signal: abort.signal });
    } catch {
      if (!abort.signal.aborted) refuse(path, "보내지 못했습니다");
      return;
    }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 401) halt("세션이 끝났습니다.");
      else if (response.status === 404) halt("자료가 없어져 올리기를 멈췄습니다.");
      else if (response.status === 507) halt(data.error || "디스크 여유 공간이 부족합니다.");
      refuse(path, data.error || `HTTP ${response.status}`);
      return;
    }
    for (const stored of data.stored || []) {
      self.stored += stored.duplicate ? 0 : 1;
      self.replaced += stored.replaced ? 1 : 0;
      self.duplicates += stored.duplicate ? 1 : 0;
    }
    for (const item of data.refused || []) refuse(item.path, item.reason);
  }

  function pump() {
    while (active < AT_ONCE && queue.length) {
      const item = queue.shift();
      active += 1;
      one(item).catch(() => refuse(item.path, "보내지 못했습니다")).finally(() => {
        active -= 1;
        self.done += 1;
        pump();
        paint();
      });
    }
    if (!active && !queue.length && self.running) {
      self.running = false;
      paint();
      onDone?.(self);
    }
  }

  self.stop = () => {
    queue.length = 0;
    abort.abort();
  };
  self.add = (items, refused, done) => {
    onDone = done;
    for (const item of refused) refuse(item.path, item.reason);
    self.total += items.length;
    queue.push(...items);
    paint();
    queueMicrotask(pump);
  };
  return self;
}
