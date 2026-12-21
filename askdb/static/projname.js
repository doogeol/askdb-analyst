// Project names (docs/project-names.md): the display name a person types, and the folder made from it.
// The server decides (askdb/projname.py); this only says early what it will say, and shows the folder.

export const NAME_RULE = "프로젝트 이름은 1~64자이며 / \\ : * ? \" < > | 와 제어 문자는 쓸 수 없습니다.";
const FORBIDDEN = /[/\\:*?"<>|]/u;
const BAD = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}\p{Co}\p{Cn}]/u;
const ID_OUT = /[^A-Za-z0-9가-힣_-]+/gu;

// The name as the server keeps it: NFC, every space one plain space, none at either end.
export function normalizeName(text) {
  return String(text ?? "").normalize("NFC").replace(/\p{Zs}+/gu, " ").replace(/^ +| +$/gu, "");
}

// "" when `text` may be a name, else the message to show.
export function nameProblem(text) {
  const raw = String(text ?? "").normalize("NFC");
  if (FORBIDDEN.test(raw) || BAD.test(raw)) return NAME_RULE;
  const name = normalizeName(raw);
  if (!name.length || Array.from(name).length > 64 || name.includes("..")) return NAME_RULE;
  return "";
}

// The folder name the server will most likely make (it adds -2 when that one is taken).
export function folderOf(text) {
  const name = normalizeName(text);
  let stem = name.replace(/ /gu, "_").replace(ID_OUT, "").replace(/_+/gu, "_");
  if (!name.startsWith("_")) stem = stem.replace(/^_+/u, "");
  if (!name.endsWith("_")) stem = stem.replace(/_+$/u, "");
  return stem.slice(0, 64) || "프로젝트";
}

// The display name of project `id` from the status list (the id itself for a project of before).
export function shownName(status, id) {
  return status?.projects?.find((p) => p.id === id)?.name || id || "";
}
