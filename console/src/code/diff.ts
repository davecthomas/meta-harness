import { languageOfPath } from "./languages";

// One line of a diff. mark: what its first column says, shown as it is. text: the code after it.
export interface DiffLine {
  kind: "add" | "del" | "ctx" | "hunk" | "words";
  mark: string;
  text: string;
  // The language of the file it is from.
  language: string;
  // Which run of changed lines it belongs to: the lines of one are next to each other in the file.
  hunk: number;
}

const HUNK = /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/;

// The file a diff's --- or +++ line names, without git's a/ or b/, a time after it, or /dev/null for no file.
function fileOf(line: string): string {
  const path = line.slice(4).split("\t")[0].trim();
  return path === "/dev/null" ? "" : path.replace(/^[ab]\//, "");
}

// The lines of a unified diff, each hunk's in the language of the file its headers name. A hunk's header says how many
// lines it has, so the text after a diff, and a commit message before one, stay words.
export function readDiff(text: string): DiffLine[] {
  const lines = text.split("\n");
  const out: DiffLine[] = [];
  let language = "";
  let hunk = 0;
  let before = 0;
  let after = 0;
  lines.forEach((line, i) => {
    const mark = line.slice(0, 1);
    const inside = before > 0 || after > 0;
    // An editor or a trim may have taken the space of an empty line that did not change.
    const kind = !inside ? null : mark === "+" ? "add" : mark === "-" ? "del" : mark === " " || line === "" ? "ctx" : null;
    if (kind) {
      if (kind !== "add") before--;
      if (kind !== "del") after--;
      out.push({ kind, mark, text: line.slice(1), language, hunk });
      return;
    }
    if (mark !== "\\") before = after = 0;
    const header = HUNK.exec(line);
    if (header) {
      before = Number(header[1] ?? 1);
      after = Number(header[2] ?? 1);
      hunk++;
    } else if (line.startsWith("--- ") && lines[i + 1]?.startsWith("+++ ")) language = languageOfPath(fileOf(line));
    else if (line.startsWith("+++ ")) language = languageOfPath(fileOf(line)) || language;
    out.push({ kind: header ? "hunk" : "words", mark: "", text: line, language: "", hunk });
  });
  return out;
}
