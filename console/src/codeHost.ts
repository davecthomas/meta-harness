// The files GitHub draws as a page rather than as lines, by extension: Markdown and the other markup it renders. The
// services' code_hosts/github.py RENDERED holds the same list (tests/test_file_links.py).
const RENDERED = new Set([
  "md", "markdown", "mdown", "mdwn", "mkd", "mkdn", "mkdown", "mdx", "rmd", "litcoffee",
  "adoc", "asc", "asciidoc", "creole", "mediawiki", "org", "pod", "rdoc", "rst", "textile", "wiki",
]);

// Where GitHub shows a file at a commit, at its lines from line to last: the one place the console builds such a link
// (codeHost.test.ts). A line's anchor does nothing on a page GitHub renders, so a file it renders opens as its lines,
// with ?plain=1.
export function fileUrl(repo: string, commit: string, path: string, line?: number | null, last?: number | null): string {
  const file = path.split("/").map(encodeURIComponent).join("/");
  const extension = /[^/]\.([^./]+)$/.exec(path)?.[1].toLowerCase() ?? "";
  const plain = RENDERED.has(extension) ? "?plain=1" : "";
  const lines = line ? `#L${line}${last && last > line ? `-L${last}` : ""}` : "";
  return `https://github.com/${repo}/blob/${commit}/${file}${plain}${lines}`;
}
