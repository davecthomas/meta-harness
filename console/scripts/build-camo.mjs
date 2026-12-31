// Draws the page of code the octopus wears as camouflage (src/brand/pages): an editor open on the octopus's own source,
// in VS Code's dark colors on black. Shiki colors it, so the sign-in page loads one small picture and no highlighter.
// Run it by hand when the page should change:
//   node scripts/build-camo.mjs
import { readFileSync, writeFileSync } from "node:fs";
import { codeToTokensBase } from "shiki";

const BRAND = new URL("../src/brand/", import.meta.url);

// The page's size and its letters', in the octopus's units: it is a little wider than the octopus, so one page covers
// all of it (skin.frag.glsl). SHOWN is how large the picture is drawn, as a share of that.
const WIDTH = 1520, LINE = 52, FONT = 38, LETTER = 22.8, GUTTER = 100, LINES = 42, SHOWN = 0.8;
const FITS = Math.floor((WIDTH - GUTTER) / LETTER);
const BLACK = "#0a0a0c", NUMBERS = "#6e7681";
// A stretch of its source with few short lines, and every color of the theme in it.
const FILE = "eyes.ts", START = "export function createEyes(";

const safe = (text) => text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
// Each run of words is put at its own place, so the letters line up in any font.
const text = (at, y, color, words) => `<tspan x="${+at.toFixed(1)}" y="${y}" fill="${color}">${safe(words)}</tspan>`;

function words(tokens, y) {
  let at = 0;
  return tokens.map(({ content, color }) => {
    const from = at + content.length - content.trimStart().length, shown = content.trim().slice(0, Math.max(0, FITS - from));
    at += content.length;
    return shown && text(GUTTER + from * LETTER, y, color, shown);
  }).join("");
}

const source = readFileSync(new URL(FILE, BRAND), "utf8").split("\n");
const first = source.findIndex((line) => line.startsWith(START));
if (first < 0) throw new Error(`${FILE} has no line that starts with "${START}"`);
const lines = source.slice(first, first + LINES);
const colored = await codeToTokensBase(lines.join("\n"), { lang: "ts", theme: "dark-plus" });
const height = LINES * LINE;
const rows = colored.map((tokens, i) => {
  const y = i * LINE + 39, number = String(first + 1 + i);
  return text(GUTTER - (number.length + 1) * LETTER, y, NUMBERS, number) + words(tokens, y);
}).join("\n");
writeFileSync(new URL("pages/code.svg", BRAND), `<svg xmlns="http://www.w3.org/2000/svg" width="${WIDTH * SHOWN}" height="${height * SHOWN}" viewBox="0 0 ${WIDTH} ${height}"><path fill="${BLACK}" d="M0 0h${WIDTH}v${height}H0z"/><text xml:space="preserve" font-family="Menlo, Consolas, 'DejaVu Sans Mono', monospace" font-size="${FONT}">${rows}</text></svg>\n`);
