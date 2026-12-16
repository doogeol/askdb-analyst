// A filesystem path written the way the computer that holds it writes it (the JS twin of osdep.display_path;
// tests/display_path_cases.json holds both to the same answers). Pure functions only: no page, no request.
//
// Windows: \\?\UNC\server\share -> \\server\share, \\?\C:\x -> C:\x, / -> \, repeated separators collapse (the
// leading \\ of a UNC path stays), a trailing separator goes except on a drive root, "D:" -> "D:\". Never a tilde.
// mac / linux: repeated / collapse, a trailing / goes except on the root, and with `tilde` the home folder reads ~
// (only when the home ends at a separator: /Users/kimchi is not under /Users/kim). Case and letters are kept.

const DRIVE = /^[A-Za-z]:$/;
const DRIVE_ROOT = /^[A-Za-z]:\\$/;

function windowsPath(text) {
  let path = text;
  if (path.startsWith("\\\\?\\UNC\\")) path = `\\\\${path.slice(8)}`;  // \\?\UNC\server\share
  else if (path.startsWith("\\\\?\\")) path = path.slice(4);  // \\?\C:\very\long
  path = path.replace(/\//g, "\\");
  const unc = path.startsWith("\\\\");
  path = (unc ? "\\\\" : "") + path.slice(unc ? 2 : 0).replace(/\\{2,}/g, "\\");
  if (DRIVE.test(path)) return `${path}\\`;  // D: -> D:\
  while (path.length > 1 && path.endsWith("\\") && !DRIVE_ROOT.test(path) && path !== "\\\\") path = path.slice(0, -1);
  return path;
}

function posixPath(text, home, tilde) {
  let path = text.replace(/\/{2,}/g, "/");
  if (path.length > 1 && path.endsWith("/")) path = path.replace(/\/+$/, "") || "/";
  if (tilde && home) {
    let base = String(home).replace(/\/{2,}/g, "/");
    if (base.length > 1) base = base.replace(/\/+$/, "");
    if (base && base !== "/") {
      if (path === base) return "~";
      if (path.startsWith(`${base}/`)) return `~${path.slice(base.length)}`;
    }
  }
  return path;
}

// kind: "windows" | "mac" | "linux"; home and tilde matter on mac and linux only.
export function displayPath(path, kind = "linux", home = "", tilde = false) {
  const text = String(path ?? "");
  if (!text) return "";
  return kind === "windows" ? windowsPath(text) : posixPath(text, home, tilde);
}

// The system of the page's own computer, when the server did not say (navigator.platform).
export function guessKind(platform = "") {
  return /^win/i.test(platform) ? "windows" : /^mac/i.test(platform) ? "mac" : "linux";
}

// A long path cut in the middle so that its start (the drive or share) and its end (the folder or file named)
// both stay: "C:\Users\…\매출\2024.xlsx". The cut prefers a separator.
export function middleEllipsis(text, max = 64) {
  const value = String(text ?? "");
  if (value.length <= max || max < 8) return value;
  const keep = max - 1;
  let tail = Math.ceil(keep * 0.6), head = keep - tail;
  const end = value.slice(value.length - tail);
  const cut = end.search(/[\\/]/);
  if (cut > 0 && cut < tail / 2) { tail -= cut; head += cut; }
  return `${value.slice(0, head)}…${value.slice(value.length - tail)}`;
}
