import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../theme";
import { ApiError, call } from "../client";
import { AccessProvider, accessOf } from "../access";
import { ErrorAlert } from "./ui";
import { Failed } from "./Failed";
import { ConfigLink } from "./ConfigLink";
import { NeedButton } from "../features/goals/needActions";
import { forget } from "../data";

// A message that names an Advanced setting says a sysadmin can change it, and the service serves the setting's key
// with it (`fix_field`). A sysadmin sees a link to the field beside the words; anyone else reads the words alone.

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const CAPPED = "Wait until older calls are 24 hours old. A sysadmin can raise Cap on Muxxy's model calls in 24 hours.";
const FIELD = "/config?kind=advanced&field=model_calls_day_usd";

function show(admin: boolean, children: ReactNode) {
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={accessOf({ roles: admin ? ["admin"] : [] })}>
        <MemoryRouter>{children}</MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
}

const links = () => screen.queryAllByTestId("setting-link").map((a) => a.getAttribute("href"));

test("an error the service answers with fix_field carries the field to the console", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ detail: CAPPED, error: "OverLimit", fix_at: "config:advanced", fix_field: "model_calls_day_usd" }), { status: 429 })),
  );
  const err = await call("/v1/talk", { method: "POST" }).catch((e: unknown) => e);
  expect(err).toBeInstanceOf(ApiError);
  expect((err as ApiError).fixField).toBe("model_calls_day_usd");
});

test("an error alert links the field it names for a sysadmin, and shows only the words to anyone else", () => {
  const capped = new ApiError(429, CAPPED, [], "OverLimit", "model_calls_day_usd");
  show(true, <ErrorAlert error={capped} />);
  expect(screen.getByText(CAPPED)).toBeTruthy();
  expect(links()).toEqual([FIELD]);
  cleanup();

  show(false, <ErrorAlert error={capped} />);
  expect(screen.getByText(CAPPED)).toBeTruthy();
  expect(links()).toEqual([]);
  cleanup();

  // A failed read gives the field as the read's own (`fixField`).
  show(true, <ErrorAlert error={CAPPED} field="model_calls_day_usd" />);
  expect(links()).toEqual([FIELD]);
});

test("an error that names no field draws no link", () => {
  show(true, <ErrorAlert error={new ApiError(503, "The planner is not answering. Try again in a minute.")} />);
  expect(links()).toEqual([]);
});

test("a press that failed for a cap links its field beside the error, for a sysadmin only", () => {
  const failure = { said: CAPPED, more: "", next: "", answered: true, partly: false, code: "OverLimit", field: "model_calls_day_usd" };
  show(true, <Failed failure={failure} />);
  expect(links()).toEqual([FIELD]);
  cleanup();
  show(false, <Failed failure={failure} />);
  expect(screen.getByText(CAPPED)).toBeTruthy();
  expect(links()).toEqual([]);
});

test("a task the disk stopped links Disk per run beside its buttons, for a sysadmin only", () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({}), { status: 200 })));
  const need = { what: "The run wrote more than its disk allows.", ref: "", action: "retry" as const, task_id: "t-1", fix_field: "disk_per_run_gb" };
  show(true, <NeedButton need={need} planning={false} goalId="g-1" label={null} onDone={() => undefined} />);
  expect(links()).toEqual(["/config?kind=advanced&field=disk_per_run_gb"]);
  cleanup();
  show(false, <NeedButton need={need} planning={false} goalId="g-1" label={null} onDone={() => undefined} />);
  expect(links()).toEqual([]);
});

// The shared link to a configuration kind: Change for whoever changes it, See for a reader, nothing for the rest.
function showKind(areas: Record<string, "none" | "read" | "approve" | "change">) {
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={accessOf({ areas })}>
        <MemoryRouter>
          <ConfigLink kind="planning" what="the percentage" />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
}

test("the shared configuration link says Change to a viewer who changes the kind", () => {
  showKind({ planning: "change" });
  const link = screen.getByRole("link", { name: "Change the percentage" });
  expect(link.getAttribute("href")).toBe("/config?kind=planning");
});

test("the shared configuration link says See to a reader", () => {
  showKind({ planning: "read" });
  expect(screen.getByRole("link", { name: "See the percentage" }).getAttribute("href")).toBe("/config?kind=planning");
  expect(screen.queryByText(/Change/)).toBeNull();
});

test("the shared configuration link is not drawn for a viewer with no access", () => {
  showKind({ planning: "none" });
  expect(screen.queryByTestId("config-link")).toBeNull();
  cleanup();
  showKind({});
  expect(screen.queryByTestId("config-link")).toBeNull();
});
