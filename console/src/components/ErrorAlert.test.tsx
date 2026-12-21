import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../theme";
import { ApiError, call, SIGNED_OUT } from "../client";
import { SignIn } from "../features/auth/SignIn";
import { AccessProvider, accessOf } from "../access";
import { ErrorAlert } from "./ui";

afterEach(() => vi.unstubAllGlobals());

const show = (node: React.ReactNode) =>
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>{node}</MemoryRouter>
    </MantineProvider>,
  );

test("a failure says what to do: try again, and where to read why", () => {
  show(<ErrorAlert error="GitHub answered 502" />);
  expect(screen.getByText("GitHub answered 502")).toBeTruthy();
  expect(screen.getByText("Reload to try again")).toBeTruthy();
  expect((screen.getByText("Sysadmin, Logs") as HTMLAnchorElement).getAttribute("href")).toContain("/sysadmin/logs?q=GitHub");
});

test("someone who is not an admin is told who can read the logs, not sent to a page that refuses them", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <AccessProvider value={accessOf({ roles: [] })}>
          <ErrorAlert error="GitHub answered 502" />
        </AccessProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByText(/ask an admin to find its warning on the Logs page/)).toBeTruthy();
  expect(screen.queryByRole("link")).toBeNull();
});

test("a page's own next step shows above the alert's buttons, which stay", () => {
  show(<ErrorAlert error="the goal is canceled" next="Start a new goal." />);
  expect(screen.getByText("Start a new goal.")).toBeTruthy();
  expect(screen.getByText("Reload to try again")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Sysadmin, Logs" })).toBeTruthy();
});

test("a page with its own button to try again turns off Reload, and the admin keeps the Logs link", () => {
  show(<ErrorAlert error="GitHub did not connect." next="Nothing changed." retry={false} />);
  expect(screen.getByText("Nothing changed.")).toBeTruthy();
  expect(screen.queryByText("Reload to try again")).toBeNull();
  expect(screen.getByRole("link", { name: "Sysadmin, Logs" })).toBeTruthy();
});

test("a lost session is said plainly and offers to sign in again", () => {
  const heard = vi.fn();
  window.addEventListener(SIGNED_OUT, heard);
  show(<ErrorAlert error={new ApiError(401, "not signed in")} />);
  expect(screen.getByText("Your session ended")).toBeTruthy();
  fireEvent.click(screen.getByText("Sign in again"));
  expect(heard).toHaveBeenCalled();
  window.removeEventListener(SIGNED_OUT, heard);
});

test("a lost session offers Sign in again in place of the page's next step and Reload, which cannot work until then", () => {
  show(<ErrorAlert error={new ApiError(401, "not signed in")} next="Press Save to try again." retry={false} />);
  expect(screen.getByText("Sign in again")).toBeTruthy();
  expect(screen.queryByText("Press Save to try again.")).toBeNull();
  expect(screen.queryByText("Reload to try again")).toBeNull();
});

test("a lost session is known by its status, never by its words", () => {
  const JIRA = "Jira is not signed in: add the secrets MH_JIRA_EMAIL and MH_JIRA_API_TOKEN.";
  show(<ErrorAlert error={JIRA} />);
  expect(screen.getByText(JIRA)).toBeTruthy();
  expect(screen.queryByText("Your session ended")).toBeNull();
  expect(screen.queryByText("Sign in again")).toBeNull();
  expect(screen.getByText("Reload to try again")).toBeTruthy();
  cleanup();

  show(<ErrorAlert error={new ApiError(503, JIRA)} />);
  expect(screen.getByText(JIRA)).toBeTruthy();
  expect(screen.queryByText("Sign in again")).toBeNull();
});

test("any request the edge answers 401 tells the app the session ended; a failed sign-in does not", async () => {
  const heard = vi.fn();
  window.addEventListener(SIGNED_OUT, heard);
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ detail: "not signed in" }), { status: 401 })));
  await expect(call("/v1/goals")).rejects.toThrow("not signed in");
  expect(heard).toHaveBeenCalledTimes(1);
  await expect(call("/auth/google", { method: "POST" })).rejects.toThrow();
  expect(heard).toHaveBeenCalledTimes(1);
  window.removeEventListener(SIGNED_OUT, heard);
});

test("the sign-in screen says the session ended, when it did", () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ google_client_id: null }), { status: 200 })));
  show(<SignIn onSignedIn={() => undefined} expired />);
  expect(screen.getByTestId("session-ended").textContent).toContain("Sessions last 36 hours");
});

test("an ApiError shows the remedy sentence of its detail, whole", () => {
  show(<ErrorAlert error={new ApiError(409, "The goal is canceled. Start a new goal to try again.")} />);
  expect(screen.getByText("The goal is canceled. Start a new goal to try again.")).toBeTruthy();
  expect(screen.queryByTestId("said-details")).toBeNull();
});

test("another error reads as unreachable, with its message under Details", () => {
  show(<ErrorAlert error={new TypeError("Failed to fetch")} />);
  expect(screen.getByText("Muxxy could not be reached. Try again.")).toBeTruthy();
  expect(screen.getByTestId("said-details").textContent).toContain("Failed to fetch");
});
