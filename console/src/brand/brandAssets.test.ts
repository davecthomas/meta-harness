// Created by the meta-harness in run t-a05e83246886:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { describe, expect, test } from "vitest";
import lockup from "./muxxy-lockup.svg?raw";
import small from "./muxxy-symbol-small.svg?raw";
import symbol from "./muxxy-symbol.svg?raw";
import { LOGO_HEIGHT, SMALL_LOGO_HEIGHT } from "./sizes";
import tagline from "./tagline.svg?raw";
import wordmark from "./wordmark.svg?raw";

// The files `npm run brand` writes. The limits are docs/technical-design.md's (Console, Brand), in bytes.
const FILES = [
  { name: "muxxy-symbol.svg", text: symbol, limit: 40_000 },
  { name: "muxxy-symbol-small.svg", text: small, limit: 40_000 },
  { name: "muxxy-lockup.svg", text: lockup, limit: 120_000 },
];
// The tab's icon, read as text without loading it as an asset.
const favicon = Object.values(
  import.meta.glob<string>("../../public/favicon.svg", { query: "?raw", import: "default", eager: true }),
)[0];
const BRAND_FILLS = ["#670fdc", "#08e7f5", "#0a0a14", "#fb5b52", "#c402f5"];

function parse(text: string): SVGSVGElement {
  const doc = new DOMParser().parseFromString(text, "image/svg+xml");
  return doc.documentElement as unknown as SVGSVGElement;
}

describe.each(FILES)("$name", ({ text, limit }) => {
  test("is one svg whose title reads Muxxy", () => {
    const svg = parse(text);
    expect(svg.tagName).toBe("svg");
    expect(svg.getAttribute("role")).toBe("img");
    const title = svg.querySelector(":scope > title");
    expect(title?.textContent).toBe("Muxxy");
    // The accessible name is the title, by id or by aria-label.
    const labelledBy = svg.getAttribute("aria-labelledby");
    if (labelledBy) expect(labelledBy.split(" ")).toContain(title?.id);
    else expect(svg.getAttribute("aria-label")).toBe("Muxxy");
  });

  test("is under its size limit before compression", () => {
    expect(new TextEncoder().encode(text).length).toBeLessThan(limit);
  });

  test("fills and outlines only with the brand's colors", () => {
    const svg = parse(text);
    const fills = Array.from(svg.querySelectorAll("[fill]")).map((el) => el.getAttribute("fill")!.toLowerCase());
    expect(fills.length).toBeGreaterThan(0);
    for (const fill of fills) expect(BRAND_FILLS).toContain(fill);
    const strokes = Array.from(svg.querySelectorAll("[stroke]")).map((el) => el.getAttribute("stroke")!.toLowerCase());
    for (const stroke of strokes) expect(BRAND_FILLS).toContain(stroke);
    expect(text).not.toMatch(/(fill|stroke)\s*:/);
  });
});

// The artwork's own cyan rim is about 10 of its 1193 units: under half a pixel at a header's size and a sixth of
// one in a tab, so on a dark background a small octopus had no edge. Each small drawing is built for the size it
// is shown at, with its cyan base outlined in the same cyan so the rim is about 1.75 pixels wide there.
describe.each([
  { name: "the header's symbol", text: symbol, pixels: LOGO_HEIGHT },
  { name: "the header's and the footer's lockup", text: lockup, pixels: LOGO_HEIGHT },
  { name: "the small symbol beside a line of text", text: small, pixels: SMALL_LOGO_HEIGHT },
  { name: "the tab's icon", text: favicon ?? "", pixels: 16 },
])("$name", ({ text, pixels }) => {
  test("has a rounded cyan outline that shows at the size it is drawn", () => {
    const svg = parse(text);
    const base = svg.querySelector("#muxxy-symbol-base")!;
    expect(base.getAttribute("stroke")).toBe(base.getAttribute("fill"));
    expect(base.getAttribute("stroke")).toBe("#08e7f5");
    expect(base.getAttribute("stroke-linejoin")).toBe("round");
    expect(base.getAttribute("stroke-linecap")).toBe("round");
    // How far the outline reaches past the artwork, in pixels: half its width, at the drawing's scale.
    const [, , , height] = svg.getAttribute("viewBox")!.split(" ").map(Number);
    const outline = (Number(base.getAttribute("stroke-width")) / 2) * (pixels / height);
    expect(outline).toBeGreaterThan(1.25);
    expect(outline).toBeLessThan(2);
  });

  test("keeps the body and its detail lines as the artwork draws them", () => {
    const svg = parse(text);
    expect(svg.querySelector("#muxxy-symbol-dark")?.getAttribute("fill")).toBe("#0a0a14");
    expect(svg.querySelector("#muxxy-symbol-purple")?.getAttribute("fill")).toBe("#670fdc");
    expect(svg.querySelector("#muxxy-symbol-dark [stroke], #muxxy-symbol-purple [stroke]")).toBeNull();
  });
});

test("the lockup holds the symbol and the Quiet Tentacle wordmark: the name in the octopus's purple alone", () => {
  const svg = parse(lockup);
  expect(svg.querySelector("#muxxy-symbol-purple")?.getAttribute("fill")).toBe("#670fdc");
  const name = svg.querySelector("#muxxy-lockup-wordmark")!;
  const fills = new Set(Array.from(name.querySelectorAll("[fill]")).map((el) => el.getAttribute("fill")!.toLowerCase()));
  expect([...fills]).toEqual(["#670fdc"]);
  // No outline and no separate "AI": the name is Muxxy.
  expect(name.querySelector("[stroke]")).toBeNull();
});

test("the splash's name and tagline are built from the same artwork, each on a canvas it fills", () => {
  const name = parse(wordmark);
  expect(name.getAttribute("aria-label")).toBe("Muxxy");
  // One path for each of its five letters, so the splash can move them one by one, all in the octopus's purple.
  const letters = Array.from(name.querySelectorAll("path"));
  expect(letters.length).toBe(5);
  for (const letter of letters) expect(letter.getAttribute("fill")).toBe("#670fdc");
  const said = parse(tagline);
  expect(said.getAttribute("aria-label")).toBe("The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale");
  const [, , width, height] = said.getAttribute("viewBox")!.split(" ").map(Number);
  // The divider, and the words under it on two lines, as text: no outline of an earlier tagline is left.
  expect(Array.from(said.querySelectorAll("text")).map((t) => t.textContent)).toEqual(["THE OPEN META-HARNESS FOR CONVERTING", "IDEAS TO DEPLOYED CODE, AT SCALE"]);
  expect(said.querySelector("#tagline-outlined-paths")).toBeNull();
  expect(width / height).toBeGreaterThan(6);
});

// The source artwork leaves a tenth of its canvas empty on each side and draws the name at under a third of
// the octopus's height. Shipped that way, a header-sized logo was an octopus of 25 pixels beside letters of 7.
test("the shipped artwork fills its canvas, and the lockup's name is most of the octopus's height", () => {
  const box = (text: string) => parse(text).getAttribute("viewBox")!.split(" ").map(Number);
  // The cyan outline reaches this far past the artwork, and the canvas holds it.
  const reach = (text: string) => Number(parse(text).querySelector("#muxxy-symbol-base")!.getAttribute("stroke-width") ?? 0) / 2;
  const [x, y, width, height] = box(symbol);
  expect(x + reach(symbol)).toBeGreaterThan(100);
  expect(y + reach(symbol)).toBeGreaterThan(100);
  expect(Math.max(width, height) - 2 * reach(symbol)).toBeLessThan(1250);
  const [, , lockupWidth, lockupHeight] = box(lockup);
  expect(lockupHeight - 2 * reach(lockup)).toBeLessThan(1200);
  // Wider than tall however short the name: the name sits beside the octopus, not under it. How much wider
  // depends on the name's length (Octofusion's lockup was over four times as wide as tall, Muxxy's about three).
  expect(lockupWidth / lockupHeight).toBeGreaterThan(2.5);
  // The name is drawn at a share of the octopus's height (WORDMARK_SHARE in build-brand.mjs): scaled up from its
  // source, not shrunk, or a header-sized logo puts tiny letters beside the octopus.
  const scale = /scale\(([\d.]+)\)/.exec(parse(lockup).querySelector("#muxxy-lockup-wordmark")!.getAttribute("transform")!);
  expect(Number(scale![1])).toBeGreaterThan(1);
});

// A stray closing brace once made the browser drop the rule after it, which placed the splash's name: the name
// then sat wherever it fell, with nothing in the tests to say so.
const sheets = import.meta.glob("/src/**/*.css", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
test("every stylesheet's braces balance", () => {
  expect(Object.keys(sheets).length).toBeGreaterThan(0);
  for (const [sheet, css] of Object.entries(sheets)) {
    let depth = 0;
    for (const char of css.replace(/\/\*[\s\S]*?\*\//g, "")) {
      if (char === "{") depth += 1;
      if (char === "}") depth -= 1;
      expect(depth, `${sheet} closes a brace it never opened`).toBeGreaterThanOrEqual(0);
    }
    expect(depth, `${sheet} leaves a brace open`).toBe(0);
  }
});
