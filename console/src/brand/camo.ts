// One round of the living skin over a still logo (skin.ts): a charge runs through it at each change of its
// camouflage, until its own purple is back. The header's logo plays it at each win (components/Logo.tsx).

import lockup from "./muxxy-lockup.svg?raw";
import symbol from "./muxxy-symbol.svg?raw";
import { cssPercent } from "../display";
import { boxOf, wear } from "./skin";
import { FIRST, roundSeconds } from "./skinClock";

// Each logo's drawing, and where a charge enters it: the top of the head. The lockup's octopus is moved by its own
// translate, so its crown is not where the symbol's is.
const LOGOS = {
  lockup: { art: lockup, enters: [640, 48] as [number, number], name: 1300 },
  symbol: { art: symbol, enters: [731, 92] as [number, number] },
};
// The logo is shown small, so its pattern is coarser than the splash's.
const GRAIN = 0.36;
// Its looks change faster, and its pages are too small to read, so they stay no longer than its photographs.
const PACE = { every: 1.9, run: 1.3, read: 0 };

export type LogoName = keyof typeof LOGOS;

// Where a drawing sits in the box that holds it, in percent of the box: whole, in the middle, as `object-fit: contain`
// places the logo's image. A narrow header squeezes the box, and the skin must lie on the drawing and not on the box.
export function placed(art: string, width: number, height: number): { left: number; top: number; width: number; height: number } {
  const box = boxOf(art);
  const scale = Math.min(width / box.width, height / box.height);
  const across = (100 * box.width * scale) / width, down = (100 * box.height * scale) / height;
  return { left: (100 - across) / 2, top: (100 - down) / 2, width: across, height: down };
}

// Plays one round over the logo that fills `host`, and ends with nothing left on it. The round's clock starts at the
// first frame the browser draws, so a tab out of view plays it when it is looked at.
export async function playRound(host: HTMLElement, name: LogoName, signal: AbortSignal): Promise<void> {
  const over = host.appendChild(document.createElement("span"));
  const { left, top, width, height } = placed(LOGOS[name].art, host.offsetWidth, host.offsetHeight);
  Object.assign(over.style, { position: "absolute", pointerEvents: "none", left: cssPercent(left), top: cssPercent(top), width: cssPercent(width), height: cssPercent(height) });
  try {
    await play(over, name, signal);
  } finally {
    over.remove();
  }
}

async function play(host: HTMLElement, name: LogoName, signal: AbortSignal): Promise<void> {
  const worn = await wear({ host, ...LOGOS[name], width: host.offsetWidth, grain: GRAIN, pace: PACE });
  if (!worn) return;
  if (!signal.aborted) {
    await new Promise<void>((done) => {
      let start: number | null = null;
      let frame = 0;
      const end = () => {
        window.cancelAnimationFrame(frame);
        signal.removeEventListener("abort", end);
        done();
      };
      const step = (now: number) => {
        start ??= now;
        const seconds = (now - start) / 1000;
        if (seconds >= roundSeconds(PACE)) return end();
        worn.draw(FIRST + seconds);
        frame = window.requestAnimationFrame(step);
      };
      frame = window.requestAnimationFrame(step);
      signal.addEventListener("abort", end);
    });
  }
  worn.stop();
}
