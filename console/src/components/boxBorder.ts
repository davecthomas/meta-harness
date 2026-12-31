// Created by the meta-harness in run t-71dd36beaf38:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { useComputedColorScheme } from "@mantine/core";
import { textColors } from "../theme";

// The border of a box in a task's timeline, the checks flow, and a goal's Board and Graph: one width and one
// neutral color for all of them. Each color meets 3:1 against the page and a card in its scheme, and against the ring a step
// that is going now wears (boxBorder.test.ts). Mantine's lighter shades (teal-6, yellow-6 and the theme's own
// border) fall under that in the light scheme, so each scheme names its own.
export const BOX_BORDER_WIDTH = 3;
// The left edge of a timeline step, which shows how the step went: wider than the rest of its border.
export const BOX_EDGE_WIDTH = 6;

export type Scheme = "light" | "dark";
// neutral: a box with no state to show. strong: a box that is picked or under the pointer. The rest carry a
// state: done (teal), needs someone (red), a warning (yellow), and now (blue, with its ring).
export type BoxColor = "neutral" | "strong" | "teal" | "red" | "yellow" | "blue" | "ring";

export const boxBorderColors: Record<Scheme, Record<BoxColor, string>> = {
  light: { neutral: "#80868b", strong: "#343a40", teal: "#099268", red: "#e03131", yellow: "#b35900", blue: "#1971c2", ring: "#d0ebff" },
  dark: { neutral: "#868e96", strong: "#dee2e6", teal: "#12b886", red: "#fa5252", yellow: "#fab005", blue: "#339af0", ring: "#0c3256" },
};

// What a box's border sits between: the box's own fill and what is around it, the page or a card.
export const boxBackgrounds: Record<Scheme, string[]> = {
  light: [textColors.light.page, textColors.light.card],
  dark: [textColors.dark.page, textColors.dark.card],
};

// The contrast ratio of two colors (WCAG 2), each "#rrggbb" or "rgb(r, g, b)" as a browser reports a style.
export function contrast(a: string, b: string): number {
  const luminance = (color: string) => {
    const hex = /^#([0-9a-f]{6})$/i.exec(color);
    const rgb = hex ? [0, 2, 4].map((i) => parseInt(hex[1].slice(i, i + 2), 16)) : (color.match(/\d+/g) ?? []).slice(0, 3).map(Number);
    if (rgb.length !== 3 || rgb.some((c) => Number.isNaN(c))) throw new Error(`not a color: ${color}`);
    const [r, g, bl] = rgb.map((c) => {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

// The border colors of the scheme on show.
export function useBoxBorder(): Record<BoxColor, string> {
  return boxBorderColors[useComputedColorScheme("light")];
}
