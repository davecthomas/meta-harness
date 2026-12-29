import { useEffect, useMemo, useState, type ReactNode } from "react";
import { Badge, Button, Group, NavLink, Paper, ScrollArea, SegmentedControl, Stack, Text, Textarea } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { api, type PullDiff } from "../../api";
import { Hunk, TINTS, usePageTheme } from "../../code/Code";
import { languageOfPath } from "../../code/languages";
import { ErrorAlert } from "../../components/ui";
import { ActionButton } from "../../components/ActionButton";
import { pressKeys } from "../../components/press";
import { plainKey } from "../../components/rowKeys";
import type { Run } from "../../action";
import { useData } from "../../data";

// One line of a file's patch, with its line numbers on the old and new side.
export interface PatchLine {
  kind: "hunk" | "add" | "del" | "ctx";
  text: string;
  old: number | null;
  new: number | null;
}

// A GitHub patch's lines, numbered from each hunk's header (@@ -a,b +c,d @@).
export function parsePatch(patch: string | null): PatchLine[] {
  if (!patch) return [];
  const out: PatchLine[] = [];
  let oldNo = 0;
  let newNo = 0;
  for (const raw of patch.split("\n")) {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw);
    if (hunk) {
      oldNo = Number(hunk[1]);
      newNo = Number(hunk[2]);
      out.push({ kind: "hunk", text: raw, old: null, new: null });
    } else if (raw.startsWith("+")) out.push({ kind: "add", text: raw.slice(1), old: null, new: newNo++ });
    else if (raw.startsWith("-")) out.push({ kind: "del", text: raw.slice(1), old: oldNo++, new: null });
    else if (!raw.startsWith("\\")) out.push({ kind: "ctx", text: raw.slice(1), old: oldNo++, new: newNo++ });
  }
  return out;
}

// The lines in runs that are next to each other in the file: each header starts one.
function hunksOf(lines: PatchLine[]): PatchLine[][] {
  const out: PatchLine[][] = [];
  for (const line of lines) {
    if (line.kind === "hunk" || !out.length) out.push([]);
    out[out.length - 1].push(line);
  }
  return out;
}

function Num({ n }: { n: number | null }) {
  return <span style={{ display: "inline-block", width: 44, textAlign: "right", paddingRight: 8, color: "var(--mantine-color-dimmed)", userSelect: "none" }}>{n ?? ""}</span>;
}

// The files a task's pull request changes, a side-by-side or unified diff of the one picked, and comments on
// the lines picked: a click picks a line, a shift-click a range. [ and ] move between files. comments: the reader
// may change the task (its `mine`); anyone else reads the diff with no line to pick.
export function Changes({ taskId, comments = true }: { taskId: string; comments?: boolean }) {
  // Read again when the task changes, as a push to its pull request does. A failed read keeps the diff shown.
  const read = useData(api.pullDiff(taskId));
  const diff: PullDiff | null = read.data;
  const error = read.error;
  const [at, setAt] = useState(0);
  const [split, setSplit] = useState(false);
  const [range, setRange] = useState<[number, number] | null>(null);
  const [comment, setComment] = useState("");

  const files = diff?.files ?? [];
  const file = files[at];
  const hunks = useMemo(() => hunksOf(parsePatch(file?.patch ?? null)), [file]);
  const theme = usePageTheme();

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (!plainKey(e)) return;
      if (e.key === "[") setAt((i) => Math.max(0, i - 1));
      if (e.key === "]") setAt((i) => Math.min(files.length - 1, i + 1));
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [files.length]);

  useEffect(() => {
    setRange(null);
    setComment("");
  }, [at]);

  function pick(n: number | null, extend: boolean) {
    if (n === null) return;
    setRange((r) => (extend && r ? [Math.min(r[0], n), Math.max(r[1], n)] : [n, n]));
  }

  // Busy from the press until the comment is posted, with a failure beside the button (action.ts).
  async function post(run: Run) {
    if (!range || !file) return;
    await run(api.commentOnLines(taskId, { path: file.path, line: range[1], start_line: range[0] < range[1] ? range[0] : null, body: comment }));
    notifications.show({ color: "teal", title: "Comment posted", message: `${file.path}:${range[0]}${range[1] > range[0] ? `-${range[1]}` : ""}` });
    setRange(null);
    setComment("");
  }

  if (error && !diff) return <ErrorAlert error={error} />;
  if (!diff) return <Text size="sm" c="dimmed">Reading the pull request…</Text>;
  const inRange = (n: number | null) => n !== null && range !== null && n >= range[0] && n <= range[1];

  const row = (l: PatchLine, code: ReactNode, i: number, side: "old" | "new" | "both") => {
    const n = side === "old" ? l.old : l.new;
    const body = (
      <>
        {side === "both" ? <><Num n={l.old} /><Num n={l.new} /></> : <Num n={n} />}
        {l.kind === "add" ? "+" : l.kind === "del" ? "-" : " "}
        {code}
      </>
    );
    // A line on the new side takes a comment: a click, Enter or Space picks it, and with Shift grows the pick to it.
    if (comments && side !== "old" && l.new !== null) {
      const line = l.new;
      return (
        <div
          key={i}
          role="button"
          tabIndex={0}
          onClick={(e) => pick(line, e.shiftKey)}
          onKeyDown={pressKeys((e) => pick(line, e.shiftKey))}
          data-testid={`line-${line}`}
          style={{ background: inRange(line) ? "var(--mantine-color-yellow-light)" : TINTS[l.kind], whiteSpace: "pre", cursor: "pointer" }}
        >
          {body}
        </div>
      );
    }
    return <div key={i} style={{ background: TINTS[l.kind], whiteSpace: "pre", cursor: "default" }}>{body}</div>;
  };

  // Each line's code in its file's colors, inside the row the page draws for it.
  const column = (side: "old" | "new" | "both") => hunks.map((lines, n) => (
    <Hunk key={`${file.path}-${n}`} component="div" lines={lines} language={languageOfPath(file.path)} theme={theme} side={side}>{(l, code, i) => row(l, code, i, side)}</Hunk>
  ));

  return (
    <Stack gap="sm">
      <ErrorAlert error={error} />
      <Group justify="space-between">
        <Text size="sm" c="dimmed">{files.length} files · {files.reduce((s, f) => s + f.additions, 0)} added · {files.reduce((s, f) => s + f.deletions, 0)} removed</Text>
        <SegmentedControl size="xs" value={split ? "split" : "unified"} onChange={(v) => setSplit(v === "split")} data={[{ value: "unified", label: "Unified" }, { value: "split", label: "Split" }]} />
      </Group>
      <Group align="flex-start" gap="sm" wrap="nowrap">
        <Paper withBorder p={4} w={260} style={{ flexShrink: 0 }}>
          <ScrollArea.Autosize mah="60vh">
            {files.map((f, i) => (
              <NavLink
                key={f.path}
                active={i === at}
                onClick={() => setAt(i)}
                label={<Text size="xs" ff="monospace" truncate>{f.path}</Text>}
                rightSection={<Group gap={4} wrap="nowrap"><Badge size="xs" color="teal" variant="light">+{f.additions}</Badge><Badge size="xs" color="red" variant="light">-{f.deletions}</Badge></Group>}
              />
            ))}
          </ScrollArea.Autosize>
        </Paper>
        <Stack gap="xs" style={{ flex: 1, minWidth: 0 }}>
          {file && <Text size="sm" ff="monospace" fw={600}>{file.path}</Text>}
          {file && !file.patch && <Text size="sm" c="dimmed">No text diff for this file (binary, or too large for GitHub to show).</Text>}
          <Paper withBorder p={0} style={{ overflow: "auto", maxHeight: "60vh", fontFamily: "var(--mantine-font-family-monospace)", fontSize: 12 }}>
            {split ? (
              <Group gap={0} align="flex-start" wrap="nowrap">
                <div style={{ flex: 1, minWidth: 0 }}>{column("old")}</div>
                <div style={{ flex: 1, minWidth: 0, borderLeft: "1px solid var(--mantine-color-default-border)" }}>{column("new")}</div>
              </Group>
            ) : (
              column("both")
            )}
          </Paper>
          {range && (
            <Paper withBorder p="sm">
              <Stack gap="xs">
                <Text size="sm" c="dimmed">Comment on {file.path}, line{range[1] > range[0] ? `s ${range[0]}-${range[1]}` : ` ${range[0]}`}. It posts to the pull request with your name.</Text>
                <Textarea aria-label="Comment" autosize minRows={2} value={comment} onChange={(e) => setComment(e.currentTarget.value)} />
                <Group justify="flex-end">
                  <Button size="xs" variant="default" onClick={() => setRange(null)}>Cancel</Button>
                  <ActionButton size="xs" disabled={!comment.trim()} doing="Posting…" run={post}>Post comment</ActionButton>
                </Group>
              </Stack>
            </Paper>
          )}
        </Stack>
      </Group>
    </Stack>
  );
}
