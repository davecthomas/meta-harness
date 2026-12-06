import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { IconLogs, IconUsers } from "@tabler/icons-react";
import { afterEach, expect, test, vi } from "vitest";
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

const show = (path = "/") =>
  render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[path]}><AdminMenu items={ITEMS} /></MemoryRouter></MantineProvider>);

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
