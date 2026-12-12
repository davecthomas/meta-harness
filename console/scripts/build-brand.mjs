// Created by the meta-harness in run t-a05e83246886:run-1 on harness:pi-careful/claude:claude-opus-5-5.

// Builds the console's brand artwork from console/brand/source: `npm run brand`.
//
// It writes src/brand/muxxy-symbol.svg, the symbol optimized for the web and cut to the octopus,
// src/brand/muxxy-symbol-small.svg, the same for the octopus drawn beside a line of text, and
// src/brand/muxxy-lockup.svg, the octopus with the magenta wordmark to its right, scaled up to read
// at a header's size, on a canvas with no empty space around them.
// The outputs are committed. The build is deterministic, so a second run changes no file.
//
// It also writes the browser icons and the web app manifest into public/, each showing the whole octopus:
// favicon.svg, favicon.ico (16, 32 and 48 pixels), favicon-32.png, apple-touch-icon.png, icon-192.png,
// icon-512.png, icon-maskable-512.png, logo-44.png and site.webmanifest. resvg's WebAssembly build turns
// SVG into pixels, so the bitmaps come out byte for byte the same on every machine.
//
// Path precision 2 and the size limits come from docs/technical-design.md (Console, Brand). Artwork is
// never redrawn or recolored: the optimizer only rewrites numbers and merges same-color paths, and the
// lockup only places and scales the two drawings. The one thing added is a cyan outline around the cyan base,
// RIM pixels wide at any size it is drawn, so a small octopus has an edge on a dark background (`outlined`).
// It also writes the splash's own two files: src/brand/wordmark.svg, the name alone, and
// src/brand/tagline.svg, the divider cut from muxxy-full-lockup.svg with the tagline's words as text under it.

import { readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { initWasm, Resvg } from "@resvg/resvg-wasm";
import { optimize } from "svgo";
import { LOGO_HEIGHT, SMALL_LOGO_HEIGHT } from "../src/brand/sizes.ts";

const consoleDir = join(dirname(fileURLToPath(import.meta.url)), "..");
const sourceDir = join(consoleDir, "brand", "source");
const outDir = join(consoleDir, "src", "brand");
const publicDir = join(consoleDir, "public");

const TITLE = "Muxxy";
const DESC = "Vector brand artwork for Muxxy, the Open Meta-Harness for Converting Ideas to Deployed Code, at Scale.";
const PRECISION = 2;
// 40 KB and 120 KB read as 40,000 and 120,000 bytes, as the size note does.
const SYMBOL_LIMIT = 40_000;
const LOCKUP_LIMIT = 120_000;
const BRAND_FILLS = ["#670fdc", "#08e7f5", "#0a0a14", "#fb5b52", "#c402f5"];
// The tagline's own cyan, in the stacked lockup it is cut from.
const TAGLINE_FILLS = [...BRAND_FILLS, "#20d9ff"];
const TAGLINE = "The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale";
// The tagline's two lines on the splash, each with the length it is set to, in the artwork's units.
const TAGLINE_LINES = [
  ["The Open Meta-Harness for Converting", 1700],
  ["Ideas to Deployed Code, at Scale", 1510],
];
if (TAGLINE_LINES.map(([words]) => words).join(" ") !== TAGLINE) throw new Error("the tagline's lines do not make the tagline");
// The splash's name and tagline, each a file of its own so the splash can bring them in one after the other.
const SPLASH_LIMIT = 60_000;
// Space between the symbol and the wordmark, in the symbol's units.
const GAP = 110;
// How tall the wordmark is drawn in the lockup, as a share of the octopus's height. The designer's own
// horizontal lockup draws it at about this. The first wordmark, with its heavy outline, needed seven tenths
// to be read at a header's size; the cleaner one reads at this, and at seven tenths it crowded the octopus.
const WORDMARK_SHARE = 0.55;
// Empty space kept around a shipped drawing, in its units, so an outline at the edge is not clipped.
const PAD = 8;
// The near-black behind the icons that cannot be transparent, and the browser's theme color.
const BACKDROP = "#0a0a14";
const THEME = "#670fdc";
// How far the cyan outline reaches past the artwork's cyan base, in pixels at whatever size it is drawn. The
// artwork's own rim is about 10 of its 1193 units: under a pixel at any size below about 120 pixels, so on a
// dark ground a small octopus was a dark purple shape with no edge. With the outline the edge is about 1.5
// pixels at 16 and about 2 from 32 to 64; the gaps between the arms stay open from about 64 pixels up.
const RIM = 1.5;
// The symbol's cyan base, under everything else: the part outlined to make the rim wider.
const BASE = /<path id="muxxy-symbol-base" fill="(#[0-9a-f]{6})"[^>]*\/>/;
// How wide a browser draws a tab's icon, in pixels: favicon.svg is built for it.
const TAB = 16;

/**
 * The bitmaps in public/. `margin` is the share of each side left empty around the octopus, and
 * `backdrop` fills the square behind it when the icon cannot be transparent. The maskable icon keeps the
 * octopus inside the middle 80 percent, the part every launcher's mask leaves visible. `shown` is how wide the
 * image is drawn on a page when that is less than its own size, so its outline is built for that width.
 * logo-44.png is the mark beside the name on the Privacy and Terms pages and in the invite email: drawn 44
 * pixels square, at twice that so it stays sharp on a sharp screen.
 */
const BITMAPS = [
  { name: "favicon-32.png", size: 32, margin: 0 },
  { name: "apple-touch-icon.png", size: 180, margin: 0.1, backdrop: BACKDROP },
  { name: "icon-192.png", size: 192, margin: 0 },
  { name: "icon-512.png", size: 512, margin: 0 },
  { name: "icon-maskable-512.png", size: 512, margin: 0.1, backdrop: BACKDROP },
  { name: "logo-44.png", size: 88, shown: 44, margin: 0 },
];
const ICO_SIZES = [16, 32, 48];

/** The manifest's icons: the ones a browser installs the console with. */
const MANIFEST_ICONS = [
  { src: "/icon-192.png", sizes: "192x192", type: "image/png" },
  { src: "/icon-512.png", sizes: "512x512", type: "image/png" },
  { src: "/icon-maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
];

/** svgo's preset-default at the measured precision, keeping the title, the description and the ids. */
function svgoConfig(keepShapes = false) {
  return {
    floatPrecision: PRECISION,
    js2svg: { eol: "lf", finalNewline: true },
    plugins: [
      {
        name: "preset-default",
        // keepShapes: each shape stays its own path, for the splash, which moves the letters one by one.
        params: { overrides: { removeDesc: false, cleanupIds: false, ...(keepShapes ? { mergePaths: false } : {}) } },
      },
      {
        // svgo drops role="img" from the root; it carries the accessible name.
        name: "keepRoleImg",
        fn: () => ({
          element: {
            enter(node, parent) {
              if (node.name === "svg" && parent.type === "root") node.attributes.role = "img";
            },
          },
        }),
      },
    ],
  };
}

/** Optimizes one source file and returns its text. */
async function optimizeSource(name, keepShapes = false) {
  const text = await readFile(join(sourceDir, name), "utf8");
  return optimize(text, { path: name, ...svgoConfig(keepShapes) }).data;
}

/** The viewBox's width and height of an optimized SVG. */
function viewBoxSize(svg) {
  const match = /<svg\b[^>]*\bviewBox="0 0 ([\d.]+) ([\d.]+)"/.exec(svg);
  if (!match) throw new Error("no viewBox at the origin in an optimized brand file");
  return { width: Number(match[1]), height: Number(match[2]) };
}

/** The drawing inside an optimized SVG: everything between the root tags, minus title and desc. */
function drawing(svg) {
  const match = /^<svg\b[^>]*>([\s\S]*)<\/svg>\s*$/.exec(svg);
  if (!match) throw new Error("an optimized brand file is not one root svg element");
  return match[1].replace(/<title\b[^>]*>[\s\S]*?<\/title>/, "").replace(/<desc\b[^>]*>[\s\S]*?<\/desc>/, "");
}

/** Where an SVG draws, in its own units: the box around everything it paints. */
function drawnBox(svg) {
  const renderer = new Resvg(svg, { font: { loadSystemFonts: false } });
  const box = renderer.getBBox();
  renderer.free();
  if (!box) throw new Error("an optimized brand file draws nothing");
  return { x: round(box.x), y: round(box.y), width: round(box.width), height: round(box.height) };
}

/**
 * How far the outline reaches past the artwork, in the symbol's units, when a frame of `extent` units around the
 * artwork is drawn `pixels` across. The frame grows by the reach on each side, so the reach is solved for the
 * frame it makes.
 */
const reach = (extent, pixels) => (RIM * extent) / (pixels - 2 * RIM);

/** The box `by` units bigger on each side. */
const grown = (box, by) => ({
  x: round(box.x - by),
  y: round(box.y - by),
  width: round(box.width + 2 * by),
  height: round(box.height + 2 * by),
});

/**
 * The symbol with its cyan base outlined in the same cyan, reaching RIM pixels past it, so the octopus has an edge
 * on a dark background. The body and its detail lines are drawn over the base, so they stay as they are. With no
 * `unitsPerPixel`, the outline's width is in screen pixels (non-scaling-stroke), the same at every size a browser
 * draws the SVG, so it never grows into a blob. resvg ignores that, so a bitmap passes its own units per pixel and
 * gets the width for its one size.
 */
function outlined(symbol, unitsPerPixel) {
  const match = BASE.exec(symbol);
  if (!match) throw new Error('the symbol has no cyan path "muxxy-symbol-base": the artwork\'s layout changed');
  const [path, color] = match;
  const width = unitsPerPixel
    ? `stroke-width="${round(2 * RIM * unitsPerPixel)}"`
    : `stroke-width="${2 * RIM}" vector-effect="non-scaling-stroke"`;
  // Round caps as well as round joins: the base path returns to its start without closing, and square ends
  // there cut a notch into the outline at the top of the head.
  const drawn = path.replace(
    `fill="${color}"`,
    `fill="${color}" stroke="${color}" ${width} stroke-linejoin="round" stroke-linecap="round"`,
  );
  return symbol.replace(path, () => drawn);
}

/**
 * The outlined symbol with no empty canvas around the octopus, and room for the outline when it is drawn
 * `pixels` tall or taller. The source leaves a tenth of the canvas empty on each side, so an image 32 pixels tall
 * drew an octopus of 25.
 */
function tightSymbol(symbol, pixels) {
  const art = drawnBox(symbol);
  const box = grown(art, PAD + reach(art.height + 2 * PAD, pixels));
  const shown = outlined(symbol);
  const framed = shown.replace(/\bviewBox="[^"]*"/, `viewBox="${box.x} ${box.y} ${box.width} ${box.height}"`);
  if (framed === shown) throw new Error("the optimized symbol has no viewBox to reframe");
  return framed;
}

/**
 * The outlined octopus with the wordmark to its right, on a canvas with no empty space around them but room for
 * the outline when it is drawn `pixels` tall or taller. The wordmark is scaled to WORDMARK_SHARE of the octopus's
 * height and centered on it, so the name reads at a header's size.
 * Its title is a plain `<title>`, with no id, and the root names itself with aria-label.
 */
function lockup(symbol, wordmark, pixels) {
  const art = drawnBox(symbol);
  const s = grown(art, reach(art.height + 2 * PAD, pixels));
  const w = drawnBox(wordmark);
  const scale = round((s.height * WORDMARK_SHARE) / w.height);
  const wordWidth = w.width * scale;
  const wordHeight = w.height * scale;
  const width = round(PAD + s.width + GAP + wordWidth + PAD);
  const height = round(s.height + 2 * PAD);
  const wordX = round(PAD + s.width + GAP - w.x * scale);
  const wordY = round(PAD + (s.height - wordHeight) / 2 - w.y * scale);
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="${TITLE}"` +
    ` shape-rendering="geometricPrecision" viewBox="0 0 ${width} ${height}">` +
    `<title>${TITLE}</title>` +
    `<desc>${DESC}</desc>` +
    `<g id="muxxy-lockup-symbol" transform="translate(${round(PAD - s.x)} ${round(PAD - s.y)})">${drawing(outlined(symbol))}</g>` +
    `<g id="muxxy-lockup-wordmark" transform="translate(${wordX} ${wordY}) scale(${scale})">${drawing(wordmark)}</g>` +
    `</svg>\n`
  );
}

/**
 * One drawing as a file of its own, on a canvas with no empty space around it: the splash's name, and its
 * tagline. `inner` is the drawing in the units of `viewBox`, the source file's own.
 */
function alone(inner, viewBox, title) {
  const whole = (box) =>
    `<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="${title}"` +
    ` shape-rendering="geometricPrecision" viewBox="${box}"><title>${title}</title>${inner}</svg>\n`;
  const box = drawnBox(whole(viewBox));
  return whole(`${round(box.x - PAD)} ${round(box.y - PAD)} ${round(box.width + 2 * PAD)} ${round(box.height + 2 * PAD)}`);
}

/**
 * The splash's tagline: the artwork's divider, and the words under it as text on two lines. The artwork draws
 * an earlier tagline as outlines, which cannot be reworded, so the words are text in the page's own heavy
 * face, in the artwork's color and outline. Each line is set to a fixed length, so it fills the divider's
 * width whatever face the browser has. The canvas is written out: the renderer here has no fonts to measure.
 */
function taglineDrawing(fromDivider) {
  const end = fromDivider.indexOf('<g id="tagline-outlined-paths"');
  if (end < 0) throw new Error('the brand file has no group "tagline-outlined-paths": the artwork\'s layout changed');
  const divider = fromDivider.slice(0, end);
  const lines = TAGLINE_LINES.map(
    ([words, length], i) =>
      `<text x="887.5" y="${1412 + i * 92}" textLength="${length}" lengthAdjust="spacingAndGlyphs">${words.toUpperCase()}</text>`,
  ).join("");
  const text =
    `<g id="tagline-text" fill="#20d9ff" stroke="#0a0a14" stroke-width="8" stroke-linejoin="round"` +
    ` paint-order="stroke fill" font-family="system-ui,-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"` +
    ` font-weight="800" font-size="70" text-anchor="middle">${lines}</g>`;
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="${TAGLINE}"` +
    ` shape-rendering="geometricPrecision" viewBox="-1 1284 1777 244"><title>${TAGLINE}</title>${divider}${text}</svg>\n`
  );
}

/** A source file's viewBox, as written. */
function viewBoxOf(svg) {
  const match = /<svg\b[^>]*\bviewBox="([^"]+)"/.exec(svg);
  if (!match) throw new Error("a brand file has no viewBox");
  return match[1];
}

/** The drawing of a source file from one of its top-level groups to its end: the stacked lockup's tagline. */
function fromGroup(svg, id) {
  const at = svg.indexOf(`<g id="${id}"`);
  if (at < 0) throw new Error(`the brand file has no group "${id}": the artwork's layout changed`);
  return svg.slice(at, svg.lastIndexOf("</svg>"));
}

/** Refuses a file that lost its title, passed its limit or paints a fill or an outline outside the colors it may have. */
function check(name, svg, limit, title = TITLE, allowed = BRAND_FILLS) {
  const bytes = Buffer.byteLength(svg, "utf8");
  if (bytes >= limit) throw new Error(`${name} is ${bytes} bytes, over its limit of ${limit}`);
  if (!svg.includes(`>${title}</title>`)) throw new Error(`${name} lost its title "${title}"`);
  const paints = [...svg.matchAll(/\b(?:fill|stroke)[=:]"?\s*([^";\s>]+)/g)].map((m) => m[1].toLowerCase()).filter((f) => f !== "none");
  const stray = paints.filter((paint) => !allowed.includes(paint));
  if (stray.length) throw new Error(`${name} has fills or outlines outside the brand's colors: ${[...new Set(stray)]}`);
  return bytes;
}

/**
 * The comments ahead of the root element of a committed output, such as the provenance header the
 * meta-harness adds to a file a run created. The optimizer drops comments, so the build keeps these, or a
 * second run, or `npm run brand` in the checks, would remove them and change a committed file.
 */
function leadingComments(old) {
  return /^(?:\s*<!--[\s\S]*?-->)+\s*/.exec(old ?? "")?.[0] ?? "";
}

/** Writes a file only when its text changed, so a second run touches nothing. */
async function writeIfChanged(path, text, old) {
  if (old === text) return "unchanged";
  await writeFile(path, text);
  return "written";
}

/** Writes a binary file only when its bytes changed. */
async function writeBytesIfChanged(path, bytes) {
  const old = await readFile(path).catch(() => null);
  if (old && old.equals(bytes)) return "unchanged";
  await writeFile(path, bytes);
  return "written";
}

/** Loads resvg's WebAssembly module from node_modules. */
async function startRenderer() {
  const require = createRequire(import.meta.url);
  await initWasm(await readFile(require.resolve("@resvg/resvg-wasm/index_bg.wasm")));
}

/** Rounds to two places, the precision of the optimized artwork. */
const round = (n) => Math.round(n * 100) / 100;

/**
 * The square, in the symbol's units, that holds the octopus with its arms. The symbol's viewBox leaves
 * empty space around the drawing; the icons drop it so the octopus fills a 16-pixel tab icon.
 */
function octopusSquare(symbol) {
  const renderer = new Resvg(symbol, { font: { loadSystemFonts: false } });
  const box = renderer.getBBox();
  renderer.free();
  if (!box) throw new Error("the optimized symbol draws nothing");
  const side = Math.ceil(Math.max(box.width, box.height));
  const x = Math.floor(box.x + box.width / 2 - side / 2);
  const y = Math.floor(box.y + box.height / 2 - side / 2);
  return { x, y, side: side + 1 };
}

/** The symbol's root element with a new viewBox, the drawing and its title left as they are. */
function reframe(symbol, square) {
  const box = `viewBox="${square.x} ${square.y} ${square.side} ${square.side}"`;
  const framed = symbol.replace(/\bviewBox="[^"]*"/, box);
  if (framed === symbol) throw new Error("the optimized symbol has no viewBox to reframe");
  return framed;
}

/** An SVG of the octopus at `size` pixels, `margin` of each side empty, on `backdrop` when given. */
function iconSvg(symbol, square, { size, margin, backdrop }) {
  const view = square.side / (1 - 2 * margin);
  const x = round(square.x + square.side / 2 - view / 2);
  const y = round(square.y + square.side / 2 - view / 2);
  const v = round(view);
  const fill = backdrop ? `<rect x="${x}" y="${y}" width="${v}" height="${v}" fill="${backdrop}"/>` : "";
  return (
    `<svg xmlns="http://www.w3.org/2000/svg" shape-rendering="geometricPrecision"` +
    ` width="${size}" height="${size}" viewBox="${x} ${y} ${v} ${v}">${fill}${drawing(symbol)}</svg>`
  );
}

/** Renders an SVG to PNG bytes at its own width and height. */
function renderPng(svg) {
  const renderer = new Resvg(svg, { font: { loadSystemFonts: false }, fitTo: { mode: "original" } });
  const image = renderer.render();
  const png = Buffer.from(image.asPng());
  image.free();
  renderer.free();
  return png;
}

/**
 * An ICO file holding one PNG per size. Every browser and Windows since Vista read PNG entries.
 * Layout: a 6-byte header, a 16-byte directory entry per image, then the images in order.
 */
function ico(images) {
  const header = Buffer.alloc(6 + 16 * images.length);
  header.writeUInt16LE(0, 0);
  header.writeUInt16LE(1, 2);
  header.writeUInt16LE(images.length, 4);
  let offset = header.length;
  images.forEach(({ size, png }, i) => {
    const at = 6 + 16 * i;
    header.writeUInt8(size >= 256 ? 0 : size, at);
    header.writeUInt8(size >= 256 ? 0 : size, at + 1);
    header.writeUInt8(0, at + 2);
    header.writeUInt8(0, at + 3);
    header.writeUInt16LE(1, at + 4);
    header.writeUInt16LE(32, at + 6);
    header.writeUInt32LE(png.length, at + 8);
    header.writeUInt32LE(offset, at + 12);
    offset += png.length;
  });
  return Buffer.concat([header, ...images.map(({ png }) => png)]);
}

/** The web app manifest's text. */
function manifest() {
  const body = {
    name: TITLE,
    short_name: TITLE,
    icons: MANIFEST_ICONS,
    background_color: BACKDROP,
    theme_color: THEME,
  };
  return `${JSON.stringify(body, null, 2)}\n`;
}

/** The icons' square with room for the outline when the octopus fills `pixels` of it. */
function outlinedSquare(symbol, pixels) {
  const square = octopusSquare(symbol);
  const by = reach(square.side, pixels);
  return { x: round(square.x - by), y: round(square.y - by), side: round(square.side + 2 * by) };
}

/** One bitmap icon's PNG bytes, its outline RIM pixels wide at the size it is shown. */
function iconPng(symbol, bitmap) {
  const pixels = (bitmap.shown ?? bitmap.size) * (1 - 2 * bitmap.margin);
  const square = outlinedSquare(symbol, pixels);
  return renderPng(iconSvg(outlined(symbol, square.side / pixels), square, bitmap));
}

/** Writes the browser icons and the manifest into public/. */
async function writePublic(symbol) {
  const faviconPath = join(publicDir, "favicon.svg");
  const oldFavicon = await readFile(faviconPath, "utf8").catch(() => null);
  const favicon = leadingComments(oldFavicon) + reframe(outlined(symbol), outlinedSquare(symbol, TAB));
  const faviconBytes = check("favicon.svg", favicon, SYMBOL_LIMIT);
  const faviconState = await writeIfChanged(faviconPath, favicon, oldFavicon);
  console.log(`${relative(consoleDir, faviconPath)}: ${faviconBytes} bytes, ${faviconState}`);

  const binaries = BITMAPS.map((bitmap) => [bitmap.name, iconPng(symbol, bitmap)]);
  const entries = ICO_SIZES.map((size) => ({ size, png: iconPng(symbol, { size, margin: 0 }) }));
  binaries.push(["favicon.ico", ico(entries)]);
  for (const [name, bytes] of binaries) {
    const path = join(publicDir, name);
    const state = await writeBytesIfChanged(path, bytes);
    console.log(`${relative(consoleDir, path)}: ${bytes.length} bytes, ${state}`);
  }

  const manifestPath = join(publicDir, "site.webmanifest");
  const oldManifest = await readFile(manifestPath, "utf8").catch(() => null);
  const manifestState = await writeIfChanged(manifestPath, manifest(), oldManifest);
  console.log(`${relative(consoleDir, manifestPath)}: ${manifestState}`);
}

async function main() {
  await startRenderer();
  const symbol = await optimizeSource("muxxy-symbol.svg");
  const wordmark = await optimizeSource("muxxy-wordmark.svg");
  // The splash's two: the name it brings out of the octopus's arms, and the tagline that rolls out under it,
  // its divider cut from the stacked lockup, its words set as text.
  const letters = await optimizeSource("muxxy-wordmark.svg", true);
  const stacked = await optimizeSource("muxxy-full-lockup.svg");
  const tagline = taglineDrawing(fromGroup(stacked, "tagline-divider"));
  // The header and the footer show the symbol and the lockup LOGO_HEIGHT tall; the small symbol sits beside
  // a line of text, SMALL_LOGO_HEIGHT tall or taller. Each canvas has room for the outline at that height.
  const outputs = [
    ["muxxy-symbol.svg", tightSymbol(symbol, LOGO_HEIGHT), SYMBOL_LIMIT],
    ["muxxy-symbol-small.svg", tightSymbol(symbol, SMALL_LOGO_HEIGHT), SYMBOL_LIMIT],
    ["muxxy-lockup.svg", lockup(symbol, wordmark, LOGO_HEIGHT), LOCKUP_LIMIT],
    // The splash's name keeps each letter its own path, so the splash can bring them in one by one.
    ["wordmark.svg", alone(drawing(letters), viewBoxOf(letters), TITLE), SPLASH_LIMIT],
    ["tagline.svg", tagline, SPLASH_LIMIT, TAGLINE, TAGLINE_FILLS],
  ];
  for (const [name, built, max, title, allowed] of outputs) {
    const path = join(outDir, name);
    const old = await readFile(path, "utf8").catch(() => null);
    const svg = leadingComments(old) + built;
    const bytes = check(name, svg, max, title, allowed);
    const state = await writeIfChanged(path, svg, old);
    console.log(`${relative(consoleDir, path)}: ${bytes} bytes, ${state}`);
  }
  await writePublic(symbol);
}

main().catch((error) => {
  console.error(`brand build failed: ${error.message}`);
  process.exit(1);
});
