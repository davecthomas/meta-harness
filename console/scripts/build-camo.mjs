// Draws the page of code the octopus wears as camouflage (src/brand/pages): an editor open on RunTask.run, the workflow
// that takes each of Muxxy's tasks to its pull request, in VS Code's dark colors on black. Shiki colors it, so the
// sign-in page loads one small picture and no highlighter.
// Run it by hand when the page should change:
//   node scripts/build-camo.mjs
import { readFileSync, writeFileSync } from "node:fs";
import { codeToTokensBase } from "shiki";

const BRAND = new URL("../src/brand/", import.meta.url);

// The page's size and its letters', in the octopus's units: it is a little wider than the octopus, so one page covers
// all of it (skin.frag.glsl). SHOWN is how large the picture is drawn, as a share of that.
const WIDTH = 1520, LINE = 52, FONT = 38, LETTER = 22.8, GUTTER = 100, SHOWN = 0.8;
const FITS = Math.floor((WIDTH - GUTTER) / LETTER);
const BLACK = "#0a0a0c", NUMBERS = "#6e7681";

const safe = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
// Each run of words is put at its own place, so the letters line up in any font.
const text = (at, y, color, words) => `<tspan x="${+at.toFixed(1)}" y="${y}" fill="${color}">${safe(words)}</tspan>`;

// A name's color. Shiki's Python grammar leaves names plain, and VS Code's Python extension colors them: a call yellow,
// a class green, a constant bright blue and any other name pale blue.
const PLAIN = "#D4D4D4";
const named = (name, called) => (/^[A-Z][A-Z\d_]+$/.test(name) ? "#4FC1FF" : /^[A-Z]/.test(name) ? "#4EC9B0" : called ? "#DCDCAA" : "#9CDCFE");
const withNames = (tokens) => {
  const line = tokens.map(({ content }) => content).join("");
  let at = 0;
  return tokens.flatMap(({ content, color }) => {
    const from = at;
    at += content.length;
    if (color.toUpperCase() !== PLAIN) return [{ content, color }];
    let part = from;
    return content.split(/([A-Za-z_]\w*)/).map((words, i) => {
      part += words.length;
      return { content: words, color: i % 2 ? named(words, line[part] === "(") : color };
    });
  });
};

function words(tokens, y) {
  let at = 0;
  return tokens.map(({ content, color }) => {
    const from = at + content.length - content.trimStart().length, shown = content.trim().slice(0, Math.max(0, FITS - from));
    at += content.length;
    return shown && text(GUTTER + from * LETTER, y, color, shown);
  }).join("");
}

// A snapshot of src/meta_harness/run_service/workflows.py: each line's number there, a tab and the line, one
// level less indented. The lists and the docstring it leaves out are folded, with "…" where each was.
const lines = readFileSync(new URL("pages/run-task.txt", BRAND), "utf8").trimEnd().split("\n").map((line) => line.split("\t"));
const colored = await codeToTokensBase(lines.map(([, code]) => code).join("\n"), { lang: "python", theme: "dark-plus" });
const height = lines.length * LINE;
const rows = colored.map((tokens, i) => {
  const y = i * LINE + 39, [number] = lines[i];
  return text(GUTTER - (number.length + 1) * LETTER, y, NUMBERS, number) + words(withNames(tokens), y);
}).join("\n");
writeFileSync(new URL("pages/code.svg", BRAND), `<svg xmlns="http://www.w3.org/2000/svg" width="${WIDTH * SHOWN}" height="${height * SHOWN}" viewBox="0 0 ${WIDTH} ${height}"><path fill="${BLACK}" d="M0 0h${WIDTH}v${height}H0z"/><text xml:space="preserve" font-family="Menlo, Consolas, 'DejaVu Sans Mono', monospace" font-size="${FONT}">${rows}</text></svg>\n`);
