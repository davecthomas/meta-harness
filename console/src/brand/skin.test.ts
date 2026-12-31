import { expect, test, vi } from "vitest";
import { flowOf } from "./flow";
import { asMask, boxOf, hasCard, sideReach, wear } from "./skin";
import { EVERY, FIRST, isPage, kindOf, LOOKS, READ, roundSeconds, RUN, skinAt, SPARK, startsOf } from "./skinClock";
import { createOctopus } from "./octopus";
import { placed } from "./camo";
import lockup from "./muxxy-lockup.svg?raw";
import checks from "./pages/checks.svg?raw";
import small from "./muxxy-symbol.svg?raw";
import symbol from "./octopus.svg?raw";
import { spawner } from "./spawn";
import wordmark from "./wordmark.svg?raw";

test("a round goes from its own purple through each look and back, with a charge at every change", () => {
  // One charge crosses it while the arms still flail, and changes nothing.
  expect(skinAt(SPARK + 0.5)).toMatchObject({ front: 0, was: 0, next: 0 });
  expect(skinAt(SPARK + 0.5).charge[1]).toBeGreaterThan(0);
  LOOKS.forEach((_, n) => {
    const during = skinAt(FIRST + startsOf()[n] + RUN / 2);
    expect([during.was, during.next]).toEqual([n, (n + 1) % LOOKS.length]);
    expect(during.front).toBeGreaterThan(0);
    expect(during.front).toBeLessThan(1);
    // The color follows the charge.
    expect(during.front).toBeLessThan(during.charge[0]);
  });
  // The round is over: its own purple all over, and no charge.
  expect(skinAt(FIRST + roundSeconds() + 0.01)).toMatchObject({ front: 1, next: 0, charge: [0, 0], second: [0, 0] });
});

test("the pages come in the order of the work, and stay long enough to read except in the header", () => {
  const stays = (read: number) => LOOKS.slice(1).map((_, n) => startsOf({ read })[n + 1] - startsOf({ read })[n]);
  expect(LOOKS.filter((_, look) => isPage(look))).toEqual(["prd", "code", "diff", "checks"]);
  stays(READ).forEach((stay, n) => expect(stay).toBe(isPage(n + 1) ? EVERY + READ : EVERY));
  expect(new Set(stays(0))).toEqual(new Set([EVERY]));
  // The clock keeps the same times: well into the longer stay, it still wears the page.
  const page = LOOKS.indexOf("code");
  const settled = FIRST + startsOf()[page - 1] + EVERY + 1;
  expect(skinAt(settled)).toMatchObject({ next: page, front: 1, charge: [0, 0] });
  expect(skinAt(settled, { read: 0 }).next).not.toBe(page);
});

test("the checks are two pages side by side with the same lines, so each can turn in its own place", () => {
  const { width, height } = boxOf(checks);
  expect([width, height % 52]).toEqual([2 * 1520, 0]);
  const rows = (from: number) => new Set([...checks.matchAll(/<text x="([\d.]+)" y="(\d+)"/g)].filter(([, x]) => Number(x) >= from && Number(x) < from + 1520).map(([, , y]) => Number(y)));
  const [running, done] = [rows(0), rows(1520)];
  expect(running.size).toBeGreaterThan(10);
  for (const y of running) expect(done.has(y), `line ${y}`).toBe(true);
  expect(done.size).toBeGreaterThan(running.size);
  expect(LOOKS.filter((_, look) => kindOf(look) === 2)).toEqual(["checks"]);
});

test("each page starts at its top when the octopus puts it on, and scrolls on without a jump as the next covers it", () => {
  const round = startsOf()[LOOKS.length - 1] + 2 * EVERY;
  for (const page of LOOKS.map((_, look) => look).filter(isPage)) {
    for (const on of [FIRST + startsOf()[page - 1], FIRST + round + startsOf()[page - 1]]) {
      expect(skinAt(on + 0.001).scroll[1]).toBeCloseTo(0, 0);
      const [before, after] = [skinAt(on + EVERY + READ - 0.01), skinAt(on + EVERY + READ + 0.01)];
      expect([before.next, after.was]).toEqual([page, page]);
      expect(after.scroll[0] - before.scroll[1]).toBeGreaterThan(0);
      expect(after.scroll[0] - before.scroll[1]).toBeLessThan(3);
    }
  }
});

test("the name changes after the octopus does, and never before its letters have arrived", () => {
  const pace = { behind: 1, run: 0.9, ready: 5.25 };
  expect(skinAt(FIRST + 1.5, pace)).toMatchObject({ front: 0, was: 0, next: 0 });
  expect(skinAt(5.5, pace)).toMatchObject({ was: 0, next: 1 });
  expect(skinAt(5.5, pace).front).toBeGreaterThan(0);
  // From the second change on it follows by the same moment each time.
  expect(skinAt(FIRST + EVERY + 0.9, pace).next).toBe(1);
  expect(skinAt(FIRST + EVERY + 1.1, pace).next).toBe(2);
});

test("the charge runs through the drawing: it goes round a gap, and reaches parts that stand apart last", () => {
  // Two arms joined at the left, and a block that stands apart at the right.
  const rows = ["111111000000", "100000000000", "100000000011", "100000000011", "111111000000"];
  const width = 12, height = 5;
  const alpha = rows.flatMap((row) => [...row].map((c) => (c === "1" ? 255 : 0)));
  const flow = flowOf(alpha, width, height, [5, 0]);
  const at = (x: number, y: number) => flow[y * width + x];
  expect(at(5, 0)).toBe(0);
  // The other arm's tip is four rows below, and the charge gets there by the long way.
  expect(at(5, 4)).toBeCloseTo(0.55, 5);
  expect(at(0, 2)).toBeGreaterThan(at(2, 0));
  expect(at(0, 2)).toBeLessThan(at(2, 4));
  expect(at(10, 2)).toBeGreaterThanOrEqual(0.55);
  expect(at(11, 2)).toBe(1);
  // With no place to enter, it runs from left to right.
  const across = flowOf(alpha, width, height, null);
  expect(across[0]).toBe(0);
  expect(across[2 * width + 11]).toBe(1);
});

test("the charge takes up each place in the drawing once, so a large drawing is worked out in a moment", () => {
  // A round head over a wide body, at the size the skin works at. Rounding once put the same places back without end.
  const width = 284, height = 282;
  let read = 0;
  const alpha = new Proxy(new Uint8Array(width * height).map((_, i) => (Math.hypot((i % width) - 142, Math.floor(i / width) - 150) < 131 ? 255 : 0)), {
    get: (of, key) => {
      if (++read > 60 * width * height) throw new Error("the same places are read over and over");
      return Reflect.get(of, key) as number;
    },
  });
  const flow = flowOf(alpha, width, height, [142.3, 10.7]);
  expect(flow[150 * width + 142]).toBeGreaterThan(0.3);
  expect(flow[279 * width + 142]).toBeGreaterThan(0.9);
});

test("each drawing the skin is worn on has the brand's purple, which the skin covers", () => {
  for (const art of [symbol, lockup, wordmark]) {
    const mask = asMask(art, 100, 50);
    expect(mask).toContain("#ff0000");
    expect(mask).not.toMatch(/#670fdc|#08e7f5/i);
    const box = boxOf(art);
    expect(box.width).toBeGreaterThan(100);
    expect(box.height).toBeGreaterThan(100);
  }
});

test("points on the octopus's skin move exactly as the drawing under them does", () => {
  const host = document.createElement("div");
  host.innerHTML = symbol;
  const svg = host.querySelector("svg")!;
  const octopus = createOctopus(svg);
  const numbers = () => (svg.querySelector("path")!.getAttribute("d") ?? "").match(/-?\d+(?:\.\d+)?/g)!.map(Number);
  octopus.draw(0, -1);
  const rest = numbers();
  const sheet = octopus.sheet(rest.filter((_, i) => !(i % 2)), rest.filter((_, i) => i % 2));
  octopus.grab(20, 1330, 2);
  octopus.draw(2.6, 0.8);
  sheet.move();
  const drawn = numbers();
  // The drawing writes one decimal, and the points began from what it wrote.
  expect(Math.max(...drawn.map((n, i) => Math.abs(n - sheet.now[i])))).toBeLessThan(0.6);
  expect(Math.max(...drawn.map((n, i) => Math.abs(n - rest[i])))).toBeGreaterThan(60);
});

test("points on the name's skin move with the letter each is on, as it swims and as it wriggles", () => {
  // Two square letters, 100 units a side, side by side: a browser measures them, and this page cannot.
  const drawn: string[] = ["", ""];
  const letter = (i: number) => {
    const left = i * 150;
    const at = (s: number) => {
      const side = Math.floor(s / 100) % 4, along = s % 100;
      return [[left + along, 0], [left + 100, along], [left + 100 - along, 100], [left, 100 - along]][side];
    };
    return {
      style: {},
      getTotalLength: () => 400,
      getPointAtLength: (s: number) => ({ x: at(s)[0], y: at(s)[1] }),
      getBBox: () => ({ x: left, y: 0, width: 100, height: 100 }),
      getAttribute: () => "",
      setAttribute: (_: string, d: string) => (drawn[i] = d),
    } as unknown as SVGPathElement;
  };
  const spawn = spawner([letter(0), letter(1)], [125, -300])!;
  // Each letter's first corner, which its outline starts at, and the first letter's middle.
  const sheet = spawn.sheet([0, 150, 50], [0, 0, 50]);
  const corner = (i: number) => (/^M(-?[\d.]+) (-?[\d.]+)/.exec(drawn[i]) ?? []).slice(1).map(Number);
  sheet.move();
  expect([...sheet.now]).toEqual([0, 0, 150, 0, 50, 50]);
  for (const seconds of [1.2, 9]) {
    spawn.draw(seconds);
    sheet.move();
    [0, 1].forEach((i) => {
      expect(sheet.now[2 * i]).toBeCloseTo(corner(i)[0], 0);
      expect(sheet.now[2 * i + 1]).toBeCloseTo(corner(i)[1], 0);
    });
  }
  // Arrived, a letter only wriggles: its middle is where it is in the word.
  expect(Math.hypot(sheet.now[4] - 50, sheet.now[5] - 50)).toBeLessThan(8);
});

test("the header's skin lies on the drawing, also where a narrow header squeezes the logo's box", () => {
  // The lockup fills its box.
  const wide = placed(lockup, 167, 53);
  for (const share of [wide.width, wide.height]) expect(share).toBeGreaterThan(99);
  // At phone width the octopus's box is narrower than it is tall: the drawing is as wide as the box, in its middle.
  const phone = placed(small, 44, 53);
  expect(phone.left).toBeCloseTo(0, 5);
  expect(phone.width).toBeCloseTo(100, 5);
  expect(phone.height).toBeCloseTo((100 * 44 * (1268.34 / 1279.39)) / 53, 1);
  expect(phone.top).toBeCloseTo((100 - phone.height) / 2, 5);
});

test("the skin reaches past the octopus as far as its arms do, and never past the page's edge", () => {
  // In the middle of a wide page there is room for all of it.
  expect(sideReach(420, 1418, { left: 500, right: 800, width: 300 }, 1300)).toBe(420);
  // On a phone it stops short of the screen's edge, so the page is no wider than the screen.
  const phone = sideReach(420, 1418, { left: 54, right: 306, width: 252 }, 360);
  expect(phone).toBeGreaterThan(0);
  expect((phone * 252) / 1418).toBeLessThan(54);
  expect(sideReach(420, 1418, { left: 0, right: 360, width: 360 }, 360)).toBe(0);
  expect(sideReach(420, 1418, { left: 0, right: 0, width: 0 }, 360)).toBe(0);
});

test("a browser that cannot draw the skin keeps the flat drawing", async () => {
  const host = document.createElement("div");
  expect(await wear({ host, art: symbol, width: 300, enters: null, grain: 1 })).toBeNull();
  expect(host.children).toHaveLength(0);
});

// A drawing context that says `renderer` draws it, as Chrome says it, and what giving it back calls.
function drawnBy(renderer: string, loseContext = vi.fn()): WebGL2RenderingContext {
  return {
    RENDERER: 1,
    getExtension: (name: string) => (name === "WEBGL_lose_context" ? { loseContext } : { UNMASKED_RENDERER_WEBGL: 2 }),
    getParameter: (what: number) => (what === 2 ? renderer : "WebKit WebGL"),
  } as unknown as WebGL2RenderingContext;
}

test.each([
  ["ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (LLVM 10.0.0) (0x0000C0DE)), SwiftShader driver)", false],
  ["llvmpipe (LLVM 17.0.6, 256 bits)", false],
  ["ANGLE (Microsoft, Microsoft Basic Render Driver Direct3D11 vs_5_0 ps_5_0, D3D11)", false],
  ["ANGLE (Apple, ANGLE Metal Renderer: Apple M5, Unspecified Version)", true],
  ["ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)", true],
  ["Apple GPU", true],
])("%s: a graphics card is %s", (renderer, card) => {
  expect(hasCard(drawnBy(renderer))).toBe(card);
});

test("a computer with no graphics card keeps the flat drawing, and loads none of the skin's pictures", async () => {
  const loseContext = vi.fn(), loaded = vi.fn();
  vi.stubGlobal("WebGL2RenderingContext", class {});
  vi.stubGlobal("Image", loaded);
  const asked = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(((kind: string) => (kind === "2d" ? {} : drawnBy("SwiftShader driver", loseContext))) as never);
  try {
    const host = document.createElement("div");
    expect(await wear({ host, art: symbol, width: 300, enters: null, grain: 1 })).toBeNull();
    expect(host.children).toHaveLength(0);
    expect(loaded).not.toHaveBeenCalled();
    // The browser holds a few contexts at once, so the one that asked is given back.
    expect(loseContext).toHaveBeenCalledOnce();
  } finally {
    asked.mockRestore();
    vi.unstubAllGlobals();
  }
});
