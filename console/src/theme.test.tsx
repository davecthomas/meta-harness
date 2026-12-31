import { render, screen } from "@testing-library/react";
import { Badge, DEFAULT_THEME, MantineProvider, type MantineTheme } from "@mantine/core";
import { expect, test } from "vitest";
import { borderColors, cssVariablesResolver, disabledInputOpacity, textColors, theme } from "./theme";

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

// The color a browser shows for fg at the given opacity over bg.
function blend(fg: string, bg: string, opacity: number): string {
  const ch = (i: number) => {
    const f = parseInt(fg.slice(i, i + 2), 16);
    const b = parseInt(bg.slice(i, i + 2), 16);
    return Math.round(f * opacity + b * (1 - opacity)).toString(16).padStart(2, "0");
  };
  return "#" + ch(1) + ch(3) + ch(5);
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

for (const scheme of ["light", "dark"] as const) {
  test(`${scheme}: secondary, placeholder and disabled text meet 4.5:1 on the page and a card`, () => {
    const c = textColors[scheme];
    const vars = cssVariablesResolver(theme as MantineTheme)[scheme];
    expect(vars["--mantine-color-dimmed"]).toBe(c.dimmed);
    expect(vars["--mantine-color-placeholder"]).toBe(c.placeholder);
    expect(vars["--mantine-color-disabled-color"]).toBe(c.disabled);
    for (const fg of [c.dimmed, c.placeholder, c.disabled]) {
      for (const bg of [c.page, c.card]) expect(contrast(fg, bg)).toBeGreaterThanOrEqual(4.5);
    }
    expect(contrast(c.disabled, c.disabledFill)).toBeGreaterThanOrEqual(4.5);
    // A disabled input is drawn at disabledInputOpacity over the page or card: blend its text and fill.
    expect(theme.components?.Input).toBeDefined();
    for (const bg of [c.page, c.card]) {
      const text = blend(c.disabled, bg, disabledInputOpacity);
      const fill = blend(c.disabledFill, bg, disabledInputOpacity);
      expect(contrast(text, fill)).toBeGreaterThanOrEqual(4.5);
      expect(contrast(text, bg)).toBeGreaterThanOrEqual(4.5);
    }
  });
}

// The browser test measures it (e2e/accessibility.e2e.ts): jsdom draws nothing, so this checks the rule is served.
test("a badge clips nothing and wraps between words, so no table column or phone screen cuts it short", () => {
  render(
    <MantineProvider theme={theme}>
      <Badge data-testid="badge">most expensive</Badge>
    </MantineProvider>,
  );
  const badge = screen.getByTestId("badge");
  expect(badge.style.overflow).toBe("visible");
  expect(badge.style.maxWidth).toBe("100%");
  expect(badge.style.height).toBe("auto");
  const label = badge.querySelector<HTMLElement>(".mantine-Badge-label")!;
  expect(label.style.whiteSpace).toBe("normal");
  expect(label.style.overflow).toBe("visible");
});

for (const scheme of ["light", "dark"] as const) {
  test(`${scheme}: a control's edge meets 3:1 on the page and a card, and the theme serves it`, () => {
    const vars = cssVariablesResolver(theme as MantineTheme)[scheme];
    expect(vars["--mh-control-border"]).toBe(borderColors[scheme].control);
    expect(vars["--mantine-color-default-border"]).toBe(borderColors[scheme].card);
    for (const bg of [textColors[scheme].page, textColors[scheme].card]) expect(contrast(borderColors[scheme].control, bg)).toBeGreaterThanOrEqual(3);
  });
}

test("each heading level is a clear step smaller than the one above it", () => {
  const sizes = (["h1", "h2", "h3", "h4", "h5", "h6"] as const).map((h) => parseFloat(String(theme.headings?.sizes?.[h]?.fontSize)));
  for (let i = 1; i < sizes.length; i++) expect(sizes[i - 1] / sizes[i]).toBeGreaterThanOrEqual(1.1);
});

// Link text sits on the page and on a card; a filled primary button carries white text. Mantine draws a link in
// the primary shade in light and in shade 4 in dark, and a filled button in the primary shade of the scheme.
for (const scheme of ["light", "dark"] as const) {
  test(`${scheme}: primary links and filled buttons meet 4.5:1`, () => {
    const shade = theme.primaryShade as { light: number; dark: number };
    const palette = DEFAULT_THEME.colors[theme.primaryColor as string];
    const link = palette[scheme === "light" ? shade.light : 4];
    const filled = palette[shade[scheme]];
    for (const bg of [textColors[scheme].page, textColors[scheme].card]) expect(contrast(link, bg)).toBeGreaterThanOrEqual(4.5);
    expect(contrast("#ffffff", filled)).toBeGreaterThanOrEqual(4.5);
  });

  test(`${scheme}: filled teal actions keep their white labels readable`, () => {
    const vars = cssVariablesResolver(theme as MantineTheme)[scheme];
    expect(vars["--mantine-color-teal-filled"]).toBe("var(--mantine-color-teal-9)");
    expect(contrast("#ffffff", DEFAULT_THEME.colors.teal[9])).toBeGreaterThanOrEqual(4.5);
    expect(contrast("#ffffff", vars["--mantine-color-teal-filled-hover"])).toBeGreaterThanOrEqual(4.5);
  });
}
