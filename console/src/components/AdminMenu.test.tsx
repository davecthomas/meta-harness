import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { IconLogs, IconUsers } from "@tabler/icons-react";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf } from "../access";
import { theme } from "../theme";
import { AdminMenu } from "./AdminMenu";

const ITEMS = [
  { label: "Users", to: "/sysadmin/users", icon: IconUsers },
  { label: "Logs", to: "/sysadmin/logs", icon: IconLogs },
];

// jsdom has no screen width: the phone query answers as a screen below Mantine's sm breakpoint would.
function onPhone(phone: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: phone && query.includes("max-width"),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
}

// A sysadmin changes the users area, so nothing else decides the name.
const ADMIN = accessOf({ areas: { users: "change" } });
const show = (path = "/", access = ADMIN) =>
  render(<MantineProvider theme={theme}><AccessProvider value={access}><MemoryRouter initialEntries={[path]}><AdminMenu items={ITEMS} /></MemoryRouter></AccessProvider></MantineProvider>);

afterEach(() => vi.unstubAllGlobals());

test("on a phone, Sysadmin opens its pages as links under itself, in the left pane", () => {
  onPhone(true);
  show();
  const entry = screen.getByRole("button", { name: "Sysadmin" });
  expect(entry.getAttribute("aria-expanded")).toBe("false");
  fireEvent.click(entry);
  expect(entry.getAttribute("aria-expanded")).toBe("true");
  // jsdom runs no transition, so Mantine's Collapse never finishes opening here: the links are found as rendered.
  expect(screen.getByRole("link", { name: "Users", hidden: true }).getAttribute("href")).toBe("/sysadmin/users");
  expect(screen.getByRole("link", { name: "Logs", hidden: true }).getAttribute("href")).toBe("/sysadmin/logs");
  expect(screen.queryByRole("menu")).toBeNull();
});

test("on a phone, the list is open while a Sysadmin page shows", () => {
  onPhone(true);
  show("/sysadmin/logs");
  expect(screen.getByRole("link", { name: "Logs" })).toBeTruthy();
});

test("on a wider screen, Sysadmin keeps its menu beside the pane", async () => {
  onPhone(false);
  show();
  fireEvent.click(screen.getByRole("button", { name: "Sysadmin" }));
  expect(await screen.findByRole("menu")).toBeTruthy();
});

test.each([
  ["a regular user", { areas: { invites: "read" } }, "System settings"],
  ["a Muxxy dev", { areas: { invites: "read", health: "read", users: "read" } }, "System settings"],
  ["a sysadmin", { areas: { users: "change" } }, "Sysadmin"],
] as const)("the menu says %s: %s", async (_who, served, name) => {
  for (const phone of [false, true]) {
    onPhone(phone);
    const { unmount } = show("/", accessOf(served));
    expect(screen.getByRole("button", { name })).toBeTruthy();
    if (!phone) {
      fireEvent.click(screen.getByRole("button", { name }));
      expect((await screen.findByRole("menu")).textContent).toContain(name);
    }
    unmount();
  }
});
