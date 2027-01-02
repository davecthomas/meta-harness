import { useMemo, useState, type ReactNode } from "react";
import { Button, Group, JsonInput, List, Modal, Paper, ScrollArea, Stack, Text, TextInput } from "@mantine/core";
import { IconDeviceFloppy, IconTrash } from "@tabler/icons-react";
import { useAction, type Run } from "../../action";
import { CodeBlock, DiffBlock } from "../../code/Code";
import type { DiffLine } from "../../code/diff";
import { JSON_CODE } from "../../code/languages";
import { ActionButton } from "../../components/ActionButton";
import { number } from "../../display";
import { describeChanges, lineDiff } from "./staging";
import { Notice } from "../../components/Notice";

// The bar above a kind's view while changes are staged: how many, against which version, and the way to
// drop them or to review and save them as the next version.
export function StagedBar(props: { count: number; version: number; onEdit: () => void; onDiscard: () => void; onReview: () => void }) {
  return (
    // Stays in view while the page scrolls, under the header: an edit far down the page is still plainly unsaved.
    <Paper withBorder p="sm" mb="md" data-testid="staged-bar" style={{ borderColor: "var(--mantine-color-yellow-5)", position: "sticky", top: 64, zIndex: 5, background: "var(--mantine-color-body)" }}>
      <Group justify="space-between" wrap="wrap" gap="sm">
        <Stack gap={0}>
          <Text size="sm" fw={600}>
            {number(props.count)} {props.count === 1 ? "change" : "changes"} not saved yet
          </Text>
          <Text size="sm" c="dimmed">Version {number(props.version)} stays active until you save this draft as version {number(props.version + 1)}.</Text>
        </Stack>
        <Group gap="xs">
          <Button size="xs" variant="default" onClick={props.onEdit}>Edit draft JSON</Button>
          <Button size="xs" variant="default" leftSection={<IconTrash size={14} />} onClick={props.onDiscard}>Discard</Button>
          <Button size="xs" leftSection={<IconDeviceFloppy size={14} />} onClick={props.onReview}>Review and save</Button>
        </Group>
      </Group>
    </Paper>
  );
}

// The lines of two documents that differ, each with the two around it that do not. Lines with others left out between
// them are in hunks of their own.
function changedLines(before: string, after: string): DiffLine[] {
  const all = lineDiff(before, after);
  let hunk = 0;
  return all.flatMap(({ sign, text }, i): DiffLine[] => {
    if (sign === " " && all.slice(Math.max(0, i - 2), i + 3).every((line) => line.sign === " ")) {
      hunk++;
      return [];
    }
    return [{ kind: sign === "+" ? "add" : sign === "-" ? "del" : "ctx", mark: `${sign} `, text, language: JSON_CODE, hunk }];
  });
}

// The review before a save: the staged changes as a diff against the active version, and the note the
// version history shows. While the save runs, the review stays open and its Save button shows it.
export function ReviewDialog(props: {
  version: number;
  before: Record<string, any>;
  after: Record<string, any>;
  onClose: () => void;
  // Saves the changes with the note, its send through `run`. The page closes the review once it is saved.
  note: string;
  onNote: (value: string) => void;
  onSave: (run: Run) => Promise<unknown>;
  // Why the service refused the save, when it did: shown here, with the dialog still open on the changes.
  reasons?: string[];
  // Each change in words, from a view whose service says them. Left out, the two documents are compared.
  changes?: string[];
  // What the service says would stop a save of this draft, checked before any save. Save is offered only with none.
  problems?: string[];
  // Whether the draft is being checked now.
  checking?: boolean;
  // What else the view says of the draft, such as a warning with its fix, above the note.
  notes?: ReactNode;
}) {
  const [json, setJson] = useState<"changes" | "draft" | null>(null);
  const saving = useAction();
  const changes = props.changes ?? describeChanges(props.before, props.after);
  const stopped = (props.problems ?? []).length > 0;
  const draft = json ? JSON.stringify(props.after, null, 2) : "";
  const lines = useMemo(() => (json === "changes" ? changedLines(JSON.stringify(props.before, null, 2), draft) : []), [json, props.before, draft]);
  return (
    <Modal opened onClose={() => !saving.busy && props.onClose()} title={`Save version ${number(props.version + 1)}`} size="xl">
      <Stack gap="md">
        {(props.reasons ?? []).length > 0 && (
          <Notice tone="error" title="Not saved: Muxxy refused this version" data-testid="review-refused" action={{ none: "beside" }}>
            <List size="sm" spacing={4}>{props.reasons!.map((r) => <List.Item key={r}>{r}</List.Item>)}</List>
            <Text size="sm" mt="xs">Go back to editing, fix each problem listed above, and save again. Your changes are still here.</Text>
          </Notice>
        )}
        <Text size="sm">Changes in this draft compared with active version {number(props.version)}:</Text>
        <ScrollArea.Autosize mah="35vh">
          <List size="sm" spacing={4} data-testid="review-changes">
            {changes.map((c) => <List.Item key={c}>{c}</List.Item>)}
          </List>
        </ScrollArea.Autosize>
        <Group gap="xs">
          <Button size="xs" variant="default" aria-expanded={json === "draft"} onClick={() => setJson(json === "draft" ? null : "draft")}>
            {json === "draft" ? "Hide draft JSON" : "Show draft JSON"}
          </Button>
          <Button size="xs" variant="default" aria-expanded={json === "changes"} onClick={() => setJson(json === "changes" ? null : "changes")}>
            {json === "changes" ? "Hide JSON changes" : "Compare JSON"}
          </Button>
        </Group>
        {json && (
          <Stack gap={4}>
            <Text size="sm" fw={500}>{json === "draft" ? "Current draft: everything you're about to save." :
              `Changes from version ${number(props.version)}: − removed from the saved version, + added to your draft. Unmarked lines are unchanged.`}</Text>
            <ScrollArea.Autosize mah="35vh">
              {json === "draft" ? <CodeBlock language={JSON_CODE} text={draft} /> : <DiffBlock lines={lines} />}
            </ScrollArea.Autosize>
          </Stack>
        )}
        {props.notes}
        <TextInput label="Note" description="Shown in the version history." value={props.note} onChange={(e) => props.onNote(e.currentTarget.value)} />
        {stopped && (
          <Notice tone="error" title="Fix these before you save" data-testid="review-problems" action={{ none: "beside" }}>
            <List size="sm" spacing={4}>{props.problems!.map((problem) => <List.Item key={problem}>{problem}</List.Item>)}</List>
          </Notice>
        )}
        <Group justify="flex-end" align="flex-start">
          <Button variant="default" disabled={saving.busy} onClick={props.onClose}>Back to editing</Button>
          {!stopped && (
            <ActionButton action={saving} disabled={props.checking} leftSection={<IconDeviceFloppy size={16} />} doing="Saving…" run={props.onSave}>
              Save as version {number(props.version + 1)}
            </ActionButton>
          )}
        </Group>
      </Stack>
    </Modal>
  );
}

// Edit JSON: the JSON of the active document with the staged changes. Applying it stages what it holds.
export function JsonDialog(props: {
  title: string;
  document: Record<string, any>;
  // Why a parsed document can't be staged; empty when it can.
  check: (document: Record<string, any>) => string[];
  onClose: () => void;
  // Stages the document. A view whose service checks a draft first answers once it has, and throws why it could not.
  onApply: (document: Record<string, any>) => void | Promise<void>;
}) {
  const [text, setText] = useState(JSON.stringify(props.document, null, 2));
  const [error, setError] = useState<string | null>(null);
  async function apply() {
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch {
      setError("Not valid JSON. Fix it and press Apply again.");
      return;
    }
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      setError("The JSON must be one object, in curly braces. Fix it and press Apply again.");
      return;
    }
    const problems = props.check(parsed as Record<string, any>);
    if (problems.length) {
      setError(`Not applied: ${problems.join("; ")}. Fix the JSON and press Apply again.`);
      return;
    }
    await props.onApply(parsed as Record<string, any>);
    props.onClose();
  }
  return (
    <Modal opened onClose={props.onClose} title={props.title} size="xl">
      <Stack gap="md">
        <JsonInput
          label="JSON"
          description="This is your current draft, including unsaved edits. Apply updates the draft. Review and save makes it active."
          value={text}
          onChange={(v) => {
            setText(v);
            setError(null);
          }}
          error={error}
          formatOnBlur
          autosize
          minRows={12}
          maxRows={40}
          styles={{ input: { fontFamily: "var(--mantine-font-family-monospace)", fontSize: 13 } }}
        />
        <Group justify="flex-end">
          <Button variant="default" onClick={props.onClose}>Cancel</Button>
          <ActionButton doing="Checking…" run={apply}>Apply</ActionButton>
        </Group>
      </Stack>
    </Modal>
  );
}
