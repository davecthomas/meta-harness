// Created by the meta-harness in run t-7bb976aba13f:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { SignIn } from "./SignIn";

afterEach(() => vi.unstubAllGlobals());

const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function show(onSignedIn: (identity: string) => void = () => undefined) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <SignIn onSignedIn={onSignedIn} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

// Google Identity Services, as the page sees it: the button calls back with an ID token.
function stubGoogle(): { press: (credential: string) => void } {
  let callback: ((r: { credential: string }) => void) | null = null;
  vi.stubGlobal("google", {
    accounts: {
      id: {
        initialize: (options: { callback: (r: { credential: string }) => void }) => (callback = options.callback),
        renderButton: (element: HTMLElement) => (element.textContent = "Sign in with Google"),
        disableAutoSelect: () => undefined,
      },
    },
  });
  return { press: (credential) => callback!({ credential }) };
}

test("a person who is not signed in sees the sign-in page with Google's button", async () => {
  stubGoogle();
  vi.stubGlobal("fetch", (url: string) => (url === "/auth/config" ? respond({ google_client_id: "client.apps.googleusercontent.com", version: "0.21.1" }) : respond({ detail: "not signed in" }, 401)));
  show();
  expect(await screen.findByText("Sign in with Google")).toBeTruthy();
  expect(screen.getByText("Sign in with the Google account on the console's access list.")).toBeTruthy();
  expect(screen.queryByTestId("session-ended")).toBeNull();
});

test("a failed sign-in shows no raw error message outside Details", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("Failed to fetch")));
  show();
  await waitFor(() => expect(screen.getByText("Muxxy could not be reached. Try again.")).toBeTruthy());
  const details = screen.queryAllByTestId("said-details");
  const outside = screen.queryAllByText(/Failed to fetch/).filter((n) => !details.some((d) => d.contains(n)));
  expect(outside).toHaveLength(0);
});

test("signing in is busy from Google's answer until the console knows who signed in, and a failure shows beside the button", async () => {
  const google = stubGoogle();
  let answer: (r: Response) => void = () => undefined;
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/auth/config") return respond({ google_client_id: "client.apps.googleusercontent.com" });
    if (url === "/auth/google") return new Promise<Response>((done) => (answer = done));
    return respond({ detail: "not stubbed" }, 404);
  });
  const signedIn = vi.fn();
  show(signedIn);
  await screen.findByText("Sign in with Google");

  act(() => google.press("google-id-token"));
  expect(screen.getByTestId("signing-in").textContent).toBe("Signing in…");
  expect(screen.getByTestId("google-sign-in").getAttribute("aria-busy")).toBe("true");

  await act(async () => answer(new Response(JSON.stringify({ detail: "this Google account is not on the access list" }), { status: 403 })));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("this Google account is not on the access list");
  expect(failed.textContent).toContain("Nothing changed.");
  expect(screen.queryByTestId("signing-in")).toBeNull();
  expect(signedIn).not.toHaveBeenCalled();
});
