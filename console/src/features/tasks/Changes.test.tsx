import { createEvent, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { colorOf, colorsHere } from "../../code/testColors";
import { theme } from "../../theme";
import { Changes, parsePatch } from "./Changes";

afterEach(() => vi.unstubAllGlobals());

const PATCH = "@@ -1,2 +1,3 @@\n keep\n-old\n+new\n+more";

test("a patch's lines are numbered on each side from its hunk header", () => {
  expect(parsePatch(PATCH).map((l) => [l.kind, l.old, l.new])).toEqual([
    ["hunk", null, null],
    ["ctx", 1, 1],
    ["del", 2, null],
    ["add", null, 2],
    ["add", null, 3],
  ]);
});

test("picking lines with a click and shift-click comments on that range", async () => {
  const posted: any[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      return Promise.resolve(new Response(JSON.stringify({ url: "u" }), { status: 201, headers: { "Content-Type": "application/json" } }));
    }
    return Promise.resolve(
      new Response(
        JSON.stringify({ repo: "o/r", number: 7, head_sha: "abc", state: "open", files: [{ path: "a.py", status: "modified", additions: 2, deletions: 1, patch: PATCH }] }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <Changes taskId="t-1" />
    </MantineProvider>,
  );

  fireEvent.click(await screen.findByTestId("line-2"));
  fireEvent.click(screen.getByTestId("line-3"), { shiftKey: true });
  fireEvent.change(screen.getByLabelText("Comment"), { target: { value: "Name it better." } });
  fireEvent.click(screen.getByRole("button", { name: "Post comment" }));

  await waitFor(() => expect(posted).toEqual([{ path: "a.py", line: 3, start_line: 2, body: "Name it better." }]));
});

test("a line is picked from the keyboard: Enter picks it, and Shift+Space on a later line grows the range", async () => {
  const posted: unknown[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      return Promise.resolve(new Response(JSON.stringify({ url: "u" }), { status: 201, headers: { "Content-Type": "application/json" } }));
    }
    return Promise.resolve(new Response(JSON.stringify({ repo: "o/r", number: 7, head_sha: "abc", state: "open", files: [{ path: "a.py", status: "modified", additions: 2, deletions: 1, patch: PATCH }] }), { status: 200 }));
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <Changes taskId="t-1" />
    </MantineProvider>,
  );

  const first = await screen.findByTestId("line-2");
  expect(first.getAttribute("role")).toBe("button");
  first.focus();
  expect(document.activeElement).toBe(first);
  fireEvent.keyDown(first, { key: "Enter" });
  expect(screen.getByText("Comment on a.py, line 2. It posts to the pull request with your name.")).toBeTruthy();

  const later = screen.getByTestId("line-3");
  const space = createEvent.keyDown(later, { key: " ", shiftKey: true });
  fireEvent(later, space);
  // Space picks and does not scroll the diff.
  expect(space.defaultPrevented).toBe(true);
  expect(screen.getByText("Comment on a.py, lines 2-3. It posts to the pull request with your name.")).toBeTruthy();

  fireEvent.change(screen.getByLabelText("Comment"), { target: { value: "Name it better." } });
  fireEvent.click(screen.getByRole("button", { name: "Post comment" }));
  await waitFor(() => expect(posted).toEqual([{ path: "a.py", line: 3, start_line: 2, body: "Name it better." }]));
});

test("Post comment is busy from the press, and a failure shows beside it", async () => {
  let refuse!: () => void;
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    init?.method === "POST"
      ? new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail: "The pull request is closed." }), { status: 422 }))))
      : Promise.resolve(new Response(JSON.stringify({ repo: "o/r", number: 7, head_sha: "abc", state: "open", files: [{ path: "a.py", status: "modified", additions: 2, deletions: 1, patch: PATCH }] }), { status: 200 })),
  );
  render(
    <MantineProvider theme={theme}>
      <Changes taskId="t-1" />
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByTestId("line-2"));
  fireEvent.change(screen.getByLabelText("Comment"), { target: { value: "Name it better." } });
  const post = screen.getByRole("button", { name: "Post comment" });
  fireEvent.click(post);
  expect(post.getAttribute("aria-busy")).toBe("true");
  expect(post.textContent).toBe("Posting…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The pull request is closed. Nothing changed.");
  expect(post.parentElement?.contains(failed)).toBe(true);
  // The comment stays, to post again.
  expect((screen.getByLabelText("Comment") as HTMLTextAreaElement).value).toBe("Name it better.");
});

test("a changed line keeps its marker, its numbers and its tint, and its code takes the file's colors in both views", async () => {
  const colors = colorsHere();
  const patch = "@@ -1,2 +1,2 @@\n import re\n-return 1\n+return 'a'\n@@ -9 +9 @@\n-x = 1\n+x = 2";
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ repo: "o/r", number: 7, head_sha: "abc", state: "open", files: [{ path: "a.py", status: "modified", additions: 2, deletions: 2, patch }] }), { status: 200 })));
  render(
    <MantineProvider theme={theme}>
      <Changes taskId="t-1" />
    </MantineProvider>,
  );
  const added = await screen.findByTestId("line-2");
  const [words, tint] = [added.textContent, added.style.background];
  expect(words).toBe("2+return 'a'");
  await colors.colored();
  expect(added.textContent).toBe(words);
  expect(added.style.background).toBe(tint);
  expect(tint).toBe("var(--code-added)");
  expect(colorOf("'a'", added)).not.toBe("");

  fireEvent.click(screen.getByText("Split"));
  await colors.colored();
  const [split] = screen.getAllByTestId("line-2");
  expect(split.textContent).toBe("2+return 'a'");
  expect(colorOf("'a'", split)).not.toBe("");
  // The old side shows the line as it was, in its own colors, and none of what was added.
  const old = split.parentElement!.parentElement!.previousElementSibling!;
  expect(old.textContent).toContain("2-return 1");
  expect(old.textContent).not.toContain("'a'");
  expect(colorOf("return", old)).not.toBe("");
});
