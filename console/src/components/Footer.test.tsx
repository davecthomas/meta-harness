// Created by the meta-harness in run t-fc9eba5bd270:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { Footer, FOOTER_LOGO_HEIGHT } from "./Footer";
import { theme } from "../theme";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => vi.unstubAllGlobals());

function renderFooter(version?: boolean) {
  return render(
    <MantineProvider theme={theme}>
      <Footer version={version} />
    </MantineProvider>,
  );
}

test("the footer holds the lockup at a size its name reads, the tagline, the version and the GitHub link", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    url === "/v1/version" ? respond({ version: "0.21.1", commit: "4a286e3c0ffee" }) : respond({ detail: "not stubbed" }, 404),
  );

  renderFooter();

  const footer = screen.getByTestId("footer");
  expect(footer.tagName).toBe("FOOTER");
  const image = within(footer).getByRole("img", { name: "Muxxy" });
  expect(image.getAttribute("src")).toContain("muxxy-lockup.svg");
  // The footer's logo was a 20-pixel symbol nobody could make out.
  expect(FOOTER_LOGO_HEIGHT).toBeGreaterThanOrEqual(53);
  expect(image.style.getPropertyValue("--image-height") || image.style.height).toContain(`${FOOTER_LOGO_HEIGHT / 16}rem`);
  expect(within(footer).getByText("The Open Meta-Harness for Converting Ideas to Deployed Code, at Scale")).toBeTruthy();
  expect(within(footer).getByRole("link", { name: "GitHub" }).getAttribute("href")).toBe("https://github.com/davecthomas/meta-harness");
  expect((await within(footer).findByTestId("version")).textContent).toBe("v0.21.1 · 4a286e3");
  expect(within(footer).getByRole("link", { name: "4a286e3" }).getAttribute("href")).toBe(
    "https://github.com/davecthomas/meta-harness/commit/4a286e3c0ffee",
  );
});

test("the footer is part of the page, never fixed to the window", () => {
  vi.stubGlobal("fetch", () => respond({ version: "0.21.1", commit: null }));
  renderFooter();
  const footer = screen.getByTestId("footer");
  expect(getComputedStyle(footer).position).not.toBe("fixed");
  expect(getComputedStyle(footer).position).not.toBe("sticky");
});

test("without the version the footer asks for none", () => {
  const fetch = vi.fn(() => respond({ version: "0.21.1", commit: null }));
  vi.stubGlobal("fetch", fetch);

  renderFooter(false);

  expect(within(screen.getByTestId("footer")).getByRole("img", { name: "Muxxy" })).toBeTruthy();
  expect(screen.queryByTestId("version")).toBeNull();
  expect(fetch).not.toHaveBeenCalled();
});

test("the footer names the gateway that runs and its library, each linked to its release", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    url === "/v1/version/gateway" ? respond({ gateway: "3.2.0", library: "4.22.0" }) : respond({ version: "0.21.1", commit: null }),
  );

  renderFooter();

  const versions = await screen.findByTestId("gateway-version");
  expect(versions.textContent).toBe("Gateway v3.2.0 · ai-api-unified v4.22.0");
  expect(within(versions).getByRole("link", { name: "v3.2.0" }).getAttribute("href")).toBe(
    "https://github.com/davecthomas/ai-api-unified-http/releases/tag/v3.2.0",
  );
  expect(within(versions).getByRole("link", { name: "v4.22.0" }).getAttribute("href")).toBe(
    "https://github.com/davecthomas/ai-api-unified/releases/tag/v4.22.0",
  );
});

test.each([
  ["cannot be read", () => respond({ detail: "the HTTP Gateway did not answer" }, 502), null],
  ["is not set up", () => respond({ gateway: null, library: null }), null],
  ["does not name its library", () => respond({ gateway: "3.2.0", library: null }), "Gateway v3.2.0"],
])("when the gateway %s, the footer shows Muxxy's version and only what is known", async (_why, answer, shown) => {
  const asked = vi.fn(answer);
  vi.stubGlobal("fetch", (url: string) => (url === "/v1/version/gateway" ? asked() : respond({ version: "0.21.1", commit: null })));

  renderFooter();

  expect((await screen.findByTestId("version")).textContent).toBe("v0.21.1");
  await waitFor(() => expect(asked).toHaveBeenCalled());
  if (shown) expect((await screen.findByTestId("gateway-version")).textContent).toBe(shown);
  else expect(screen.queryByTestId("gateway-version")).toBeNull();
});
