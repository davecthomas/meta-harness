import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { DisplayLocale } from "./DisplayLocale";
import { money, setLocale } from "../display";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  vi.unstubAllGlobals();
  setLocale(null);
});

function Amount() {
  return <span data-testid="amount">{money(1234.5)}</span>;
}

test("the parts under it write in the locale the services serve, and in en-US until it lands", async () => {
  let answer: (value: Response) => void = () => {};
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/display") return new Promise<Response>((done) => (answer = done));
    return respond({ detail: "not stubbed" }, 404);
  });
  render(<DisplayLocale signedIn><Amount /></DisplayLocale>);
  expect(screen.getByTestId("amount").textContent).toBe("$1,234.50");
  answer(new Response(JSON.stringify({ locale: "de-DE", time_zone: "Europe/Berlin" }), { status: 200 }));
  await waitFor(() => expect(screen.getByTestId("amount").textContent).toBe("1.234,50\u00a0$"));
});

test("a read that fails leaves en-US", async () => {
  vi.stubGlobal("fetch", () => respond({ detail: "the planner did not answer" }, 502));
  render(<DisplayLocale signedIn><Amount /></DisplayLocale>);
  expect(screen.getByTestId("amount").textContent).toBe("$1,234.50");
});
