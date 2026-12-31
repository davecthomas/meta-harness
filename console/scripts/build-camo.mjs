// Draws the pages the octopus wears as camouflage (src/brand/pages): Muxxy's work from an idea to a live change. A
// requirements document, an editor open on the workflow that runs a task, a pull request's diff, and its checks in a
// terminal. All are snapshots of this repository (src/brand/pages/README.md). Shiki colors the code, so the sign-in page
// loads small pictures and no highlighter. Run it by hand when a page should change:
//   node scripts/build-camo.mjs
import { readFileSync, writeFileSync } from "node:fs";
import { codeToTokensBase } from "shiki";

const PAGES = new URL("../src/brand/pages/", import.meta.url);
const read = (name) => readFileSync(new URL(name, PAGES), "utf8").trimEnd().split("\n");

// A page's width in the octopus's units: a little wider than the octopus, so one page covers all of it
// (skin.frag.glsl). SHOWN is how large the picture is drawn, as a share of that.
const WIDTH = 1520, SHOWN = 0.8, LINE = 52;
const MONO = "Menlo, Consolas, 'DejaVu Sans Mono', monospace", SANS = "Helvetica, Arial, 'Liberation Sans', sans-serif";

const safe = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const text = (x, y, color, words, more = "") => `<text x="${+x.toFixed(1)}" y="${y}" fill="${color}"${more}>${safe(words)}</text>`;
const band = (y, height, color, x = 0, width = WIDTH) => `<path fill="${color}" d="M${x} ${y}h${width}v${height}H${x}z"/>`;
function save(name, height, back, font, size, body, width = WIDTH) {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width * SHOWN}" height="${height * SHOWN}" viewBox="0 0 ${width} ${height}">${band(0, height, back, 0, width)}<g xml:space="preserve" font-family="${font}" font-size="${size}">${body.join("\n")}</g></svg>\n`;
  writeFileSync(new URL(name, PAGES), svg);
}

// A name's color. Shiki's Python grammar leaves names plain, where an editor and GitHub color a call, a class and a
// constant.
const withNames = (tokens, plain, colors) => {
  const line = tokens.map(({ content }) => content).join("");
  const named = (name, called) => (/^[A-Z][A-Z\d_]+$/.test(name) ? colors.constant : /^[A-Z]/.test(name) ? colors.type : called ? colors.call : colors.name);
  let at = 0;
  return tokens.flatMap(({ content, color }) => {
    let part = at;
    at += content.length;
    if (color.toUpperCase() !== plain.toUpperCase()) return [{ content, color }];
    return content.split(/([A-Za-z_]\w*)/).map((words, i) => {
      part += words.length;
      return { content: words, color: i % 2 ? named(words, line[part] === "(") : color };
    });
  });
};
// One line of code from x on, each run of words put at its own place, so the letters line up in any font.
function coded(tokens, x, y, letter) {
  const fits = Math.floor((WIDTH - x) / letter);
  let at = 0;
  return tokens.map(({ content, color }) => {
    const from = at + content.length - content.trimStart().length, shown = content.trim().slice(0, Math.max(0, fits - from));
    at += content.length;
    return shown && text(x + from * letter, y, color, shown);
  }).join("");
}

// The editor, in VS Code's dark colors on black. Each line of the snapshot is its number, a tab and the line, one level
// less indented than in the file. What it leaves out is folded, with "…" where it was.
{
  const LETTER = 22.8, CODE = 100;
  const lines = read("run-task.txt").map((line) => line.split("\t"));
  const colored = await codeToTokensBase(lines.map(([, code]) => code).join("\n"), { lang: "python", theme: "dark-plus" });
  const colors = { constant: "#4FC1FF", type: "#4EC9B0", call: "#DCDCAA", name: "#9CDCFE" };
  save("code.svg", lines.length * LINE, "#0a0a0c", MONO, 38, colored.map((tokens, i) => {
    const y = i * LINE + 39, [number] = lines[i];
    return text(CODE - (number.length + 1) * LETTER, y, "#6e7681", number) + coded(withNames(tokens, "#D4D4D4", colors), CODE, y, LETTER);
  }));
}

// The pull request, as GitHub's dark page shows its files: each line's number before and after, its sign and its faint
// tint.
{
  const LETTER = 20.4, CODE = 222, TOP = 300;
  const TINTS = { "+": ["#12261e", "#1c4428", "#3fb950"], "-": ["#25171c", "#542426", "#f85149"], " ": ["#0d1117", "#0d1117", "#e6edf3"], "@": ["#121d2f", "#1b3050", "#8b949e"] };
  const lines = read("pull-request.diff");
  // Each side of each piece is colored as its own code, as GitHub does it: the lines before the change, then those after.
  const colored = lines.map(() => []);
  const starts = lines.flatMap((line, i) => (line[0] === "@" ? [i] : []));
  for (const [n, start] of starts.entries()) {
    for (const out of ["+", "-"]) {
      const side = lines.map((_, i) => i).slice(start + 1, starts[n + 1]).filter((i) => lines[i][0] !== out);
      const code = side.map((i) => lines[i].slice(1));
      // A piece that starts inside a docstring has its end and not its start: it is given one, on a line of its own.
      const inside = /\S.*"""/.test(code.find((line) => line.includes('"""')) ?? "") && !/^\s*"""/.test(code.find((line) => line.includes('"""')));
      const tokens = await codeToTokensBase([...(inside ? ['"""'] : []), ...code].join("\n"), { lang: "python", theme: "github-dark-default" });
      side.forEach((i, at) => (colored[i] = tokens[at + (inside ? 1 : 0)]));
    }
  }
  const colors = { constant: "#79c0ff", type: "#ffa657", call: "#d2a8ff", name: "#e6edf3" };
  const body = [
    text(60, 92, "#e6edf3", "The check of a repo's AGENTS.md rules repeats…", ` font-family="${SANS}" font-size="58" font-weight="600"`),
    `<rect x="60" y="126" width="190" height="60" rx="30" fill="#8957e5"/>`,
    text(92, 168, "#ffffff", "Merged", ` font-family="${SANS}" font-size="36" font-weight="600"`),
    text(276, 168, "#8b949e", "#2216 into main · 3 files changed", ` font-family="${SANS}" font-size="38"`),
    band(212, 74, "#161b22"),
    text(60, 261, "#e6edf3", "src/meta_harness/planner/lessons.py"),
    text(60 + 38 * LETTER, 261, "#3fb950", "+65"),
    text(60 + 42 * LETTER, 261, "#f85149", "-15"),
  ];
  let was = 0, is = 0;
  lines.forEach((line, i) => {
    const kind = TINTS[line[0]] ? line[0] : " ", [back, margin, mark] = TINTS[kind], top = TOP + i * LINE, y = top + 37;
    if (kind === "@") [was, is] = /-(\d+).*?\+(\d+)/.exec(line).slice(1).map(Number);
    body.push(band(top, LINE, back) + (kind === " " ? "" : band(top, LINE, margin, 0, 172)));
    if (kind === "@") return body.push(text(CODE - 26, y, mark, line.slice(0, 60)));
    if (kind !== "+") body.push(text(14, y, "#8b949e", String(was++), ' font-size="30"'));
    if (kind !== "-") body.push(text(96, y, "#8b949e", String(is++), ' font-size="30"'));
    if (kind !== " ") body.push(text(CODE - 34, y, mark, kind));
    body.push(coded(withNames(colored[i], "#E6EDF3", colors), CODE, y, LETTER));
  });
  save("diff.svg", TOP + lines.length * LINE, "#0d1117", MONO, 34, body);
}

// The terminal, with the pull request's checks, its merge and its deploy. It is two pages side by side: every line still
// to come, and every line done. The skin goes from the first to the second one line at a time (skin.frag.glsl), so its
// lines are LINE apart from the top, with nothing between them.
{
  const LETTER = 22.8, TIME = 60, NAME = 250, BLANK = 7;
  const RUNS = "#d29922", PASSED = "#3fb950", WORDS = { $: "#e6edf3", passed: PASSED, merged: "#a371f7", live: "#39c5cf" };
  const lines = read("checks.txt").map((line) => line.split("\t"));
  const fits = Math.floor((WIDTH - NAME) / LETTER);
  const row = (x, y, color, time, name) => text(x + TIME, y, color, time) + text(x + NAME, y, color, name.slice(0, fits));
  save("checks.svg", (lines.length + BLANK) * LINE, "#0c0c0e", MONO, 38, lines.flatMap(([kind, name], i) => {
    const y = i * LINE + 39;
    if (!name) return [];
    if (kind === "$") return [0, WIDTH].map((x) => text(x + TIME, y, WORDS.$, `$ ${name}`));
    if (kind in WORDS) return [row(WIDTH, y, WORDS[kind], "✓", name)];
    return [row(0, y, RUNS, "●", name), row(WIDTH, y, PASSED, `✓ ${kind}`, name)];
  }), 2 * WIDTH);
}

// The requirements document, black on white, its paragraphs filled out to the page's width.
{
  const LEFT = 90, INK = "#1f2328", FITS = 74;
  const plain = (words) => words.replace(/[`*]/g, "").replace(/\[([^\]]+)\]\([^)]+\)/g, "$1");
  const blocks = [];
  for (const line of read("prd.md")) {
    if (/^(#|- |\*\*)/.test(line) || !line.trim() || !blocks.at(-1)) blocks.push(line);
    else blocks[blocks.length - 1] = `${blocks.at(-1)} ${line.trim()}`.trim();
  }
  const body = [];
  let y = 150;
  const put = (words, size, gap, x = LEFT, bold = false) => {
    y += gap;
    body.push(text(x, y, INK, words, ` font-size="${size}"${bold ? ' font-weight="700"' : ""}`));
  };
  for (const block of blocks.filter((one) => one.trim())) {
    const words = plain(block.replace(/^(#+|-) /, ""));
    if (block.startsWith("# ")) put(words, 92, 100, LEFT, true);
    else if (block.startsWith("## ")) put(words, 66, 112, LEFT, true);
    else if (block.startsWith("**")) put(words, 48, 88, LEFT, true);
    else {
      const point = block.startsWith("- "), x = LEFT + (point ? 50 : 0), rows = [""];
      for (const word of words.split(" ")) {
        if (`${rows.at(-1)} ${word}`.length > FITS - (point ? 3 : 0)) rows.push(word);
        else rows[rows.length - 1] = `${rows.at(-1)} ${word}`.trim();
      }
      rows.forEach((row, i) => {
        put(row, 40, i ? 54 : 70, x);
        if (point && !i) body.push(`<circle cx="${LEFT + 20}" cy="${y - 13}" r="7" fill="${INK}"/>`);
      });
    }
  }
  save("prd.svg", y + 60, "#ffffff", SANS, 40, body);
}
