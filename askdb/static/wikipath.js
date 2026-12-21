// What a wiki address is made of: a page is a file whose name ends in `.md` or `.mdx` (docs/design-mdx.md D1).
// Pure: no imports, no DOM. Every place that took ".md" for "a page" asks these four instead.
export const PAGE_EXT = /\.(mdx?)$/i;

// ".md" | ".mdx" | "" (lower case; an upper-case suffix is no page, as on the server).
export const extOf = (path) => {
  const name = String(path || "").split("/").pop();
  return name.endsWith(".mdx") && name.length > 4 ? ".mdx" : name.endsWith(".md") && name.length > 3 ? ".md" : "";
};

// The path without its page extension; anything else is returned as it is.
export const stemOf = (path) => {
  const text = String(path || "");
  const ext = extOf(text);
  return ext ? text.slice(0, -ext.length) : text;
};

export const isPage = (path) => extOf(path) !== "";

// "md" | "mdx" for a page path; "md" for anything else (an address without an extension means `.md`, then `.mdx`).
export const typeOf = (path) => (extOf(path) === ".mdx" ? "mdx" : "md");
