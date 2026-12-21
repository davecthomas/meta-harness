import { act, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forget } from "../../data";
import { theme } from "../../theme";
import { TRUST_LEVELS } from "../../components/TrustLevel";
import { MyTrust } from "./MyTrust";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

// The person signed in, and the level the planner answers a Muxxy dev.
function show(role: string, level = "new") {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const body = url === "/v1/me" ? { identity: "ana@example.com", roles: ["operator"], role } : { level };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MyTrust /></MantineProvider>);
  return asked;
}

test.each([
  ["new", "New", "A sysadmin approves each of your first changes to Muxxy before it merges."],
  ["reviewed", "Reviewed", "A sysadmin or a trusted Muxxy dev approves each of your changes to Muxxy before it merges."],
  ["trusted", "Trusted", "Your changes to Muxxy merge the way their goal says, so at YOLO they merge on their own. A sysadmin still spot-checks some of them first."],
])("a Muxxy dev's Settings show the level %s with what it means", async (level, name, says) => {
  show("muxxy_dev", level);
  const card = await screen.findByTestId("my-trust");
  expect(card.textContent).toBe(`Your work on MuxxyTrust level${name}${says}`);
});

test("no level's words hold a number, a count or the rule behind it", () => {
  for (const { name, says } of Object.values(TRUST_LEVELS)) expect(`${name} ${says}`).not.toMatch(/\d|%|score|share|percent|\b(one|two|three|ten) (change|of)/i);
});

test.each(["user", "admin"])("someone whose role is %s has no trust level: nothing is read or shown", async (role) => {
  const asked = show(role);
  await vi.waitFor(() => expect(asked).toContain("/v1/me"));
  await act(async () => {
    await new Promise((done) => setTimeout(done, 0));
  });
  expect(screen.queryByTestId("my-trust")).toBeNull();
  expect(asked).not.toContain("/v1/me/trust");
});
