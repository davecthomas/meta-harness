import { act, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { AccessProvider, accessOf, type Access } from "../../access";
import { forget } from "../../data";
import { theme } from "../../theme";
import { TRUST_LEVELS } from "../../components/TrustLevel";
import { MyTrust } from "./MyTrust";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

const DEV = accessOf({ areas: { own_goal: "change", team_goal: "read" } });

// Settings for a person with this access, and the level the planner answers them.
function show(access: Access, level: string | null) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify({ level }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><AccessProvider value={access}><MyTrust /></AccessProvider></MantineProvider>);
  return asked;
}

test.each([
  ["new", "New", "A sysadmin approves each of your first changes to Muxxy before it merges."],
  ["reviewed", "Reviewed", "A sysadmin or a trusted Muxxy dev approves each of your changes to Muxxy before it merges."],
  ["trusted", "Trusted", "Your changes to Muxxy merge the way their goal says, so at YOLO they merge on their own. A sysadmin still spot-checks some of them first."],
])("a Muxxy dev's Settings show the level %s with what it means", async (level, name, says) => {
  show(DEV, level);
  const card = await screen.findByTestId("my-trust");
  expect(card.textContent).toBe(`Your work on MuxxyTrust level${name}${says}`);
});

test("no level's words hold a number, a count or the rule behind it", () => {
  for (const { name, says } of Object.values(TRUST_LEVELS)) expect(`${name} ${says}`).not.toMatch(/\d|%|score|share|percent|\b(one|two|three|ten) (change|of)/i);
});

test.each([
  ["a sysadmin, whom the planner gives no level", accessOf({ roles: ["admin"] }), ["/v1/me/trust"]],
  ["a regular user, who is not asked about", accessOf({ areas: { own_goal: "change", team_goal: "none" } }), []],
] as const)("Settings show no trust level to %s", async (_who, access, reads) => {
  const asked = show(access, null);
  await act(async () => {
    await new Promise((done) => setTimeout(done, 0));
  });
  expect(screen.queryByTestId("my-trust")).toBeNull();
  expect(asked).toEqual(reads);
});
