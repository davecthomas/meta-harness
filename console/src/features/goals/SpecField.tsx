import { useEffect, useState } from "react";
import { Anchor, Checkbox, FileInput, Group, Loader, Paper, SegmentedControl, Select, Stack, Text, TextInput, Title, UnstyledButton } from "@mantine/core";
import { IconChevronDown, IconChevronRight } from "@tabler/icons-react";
import { api, type Stage } from "../../api";
import { RepoPick } from "./RepoPick";
import { ChoiceField } from "../trackers/GoalTrackerFields";
import { ReadFailed } from "../../components/ReadFailed";
import { useAsked, useData } from "../../data";
import { number } from "../../display";

// The most a specification holds, as the planner accepts it (planner/specs.py).
export const SPEC_MAX_CHARS = 200_000;

// A file's text. FileReader, since not every browser gives a file a text() of its own.
function read(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error ?? new Error(`${file.name} could not be read`));
    reader.readAsText(file);
  });
}

// A goal's specification, one of two ways: a document's text with its name, or an issue of the goal's tracker
// (a Jira epic), whose description is the specification. source: where it lives, which the planner keeps with it
// (planner/specs.py): a file in one of the goal's repos, sent with its repo and its path as the name, an upload, or
// the issue.
export type GoalSpec = { name: string; text: string; source?: "file" | "upload"; repo?: string } | { ref: string; source?: "issue" };

// A file of a repo's as a goal's specification.
export const specOf = (repo: string, file: { path: string; text: string }): GoalSpec => ({ name: file.path, text: file.text, source: "file", repo });

type From = "repo" | "issue" | "upload";

// What a goal of a type does, up to the stage it stops after, and what it does it to in general words: its box's title
// joins the two, and its page's heading names the document, label, issues or pull request in place of `what`
// (GoalHeading.tsx). stages: the goal's own stages, which lack Review and Improve for a document goal from before
// them. Null for a type this console does not know.
export function goalTypeWords(type: string, stop: Stage | null | undefined, stages?: Stage[]): { does: string; what: string } | null {
  switch (type) {
    case "spec": {
      const reviews = !stages || stages.includes("review");
      if (stop === "review") return { does: "Review", what: "a document" };
      if (stop === "improve") return { does: "Review and improve", what: "a document" };
      if (stop === "plan") return { does: reviews ? "Review, improve, and plan from" : "Plan from", what: "a document" };
      return { does: reviews ? "Review, improve, plan, and build from" : "Plan and build from", what: "a document" };
    }
    case "pull_request":
      if (stop === "comment") return { does: "Review", what: "a pull request" };
      return { does: stop === "merge" ? "Review, fix, and merge" : "Review and fix", what: "a pull request" };
    case "watch":
      return { does: "Watch", what: "a label" };
    case "self_healing":
      return { does: "Self-healing system", what: "" };
    case "issues":
      return { does: stop === "plan" ? "Plan" : "Plan and build", what: "existing issues" };
    case "describe":
      return { does: stop === "plan" ? "Plan from" : "Plan and build from", what: "a description" };
    default:
      return null;
  }
}

// The same words as one title.
export function goalTypeTitle(type: string, stop: Stage | null | undefined, stages?: Stage[]): string | null {
  const words = goalTypeWords(type, stop, stages);
  return words && `${words.does} ${words.what}`.trim();
}

// What the goal does with the document, up to the stage it stops after: its box's title.
export function documentTitle(stop: Stage | null | undefined): string {
  return goalTypeTitle("spec", stop) ?? "";
}


// A document picked from one of the goal's repos: the repo's Markdown and text files are listed, the likeliest
// specifications first, and the one picked is read as the specification. When the list cannot be read, or the
// repo holds more files than it offers, the path is typed.
function RepoFile({ repos, onLoaded }: { repos: string[]; onLoaded: (spec: GoalSpec) => void }) {
  const [repo, setRepo] = useState(repos[0] ?? "");
  const [typed, setTyped] = useState("");
  // The file picked, and when: it is the specification once a read of it made since then lands.
  const [picked, setPicked] = useState<{ repo: string; path: string; at: number } | null>(null);
  const names = repos.join(",");

  // A repo the goal no longer names is no longer where its specification is picked.
  useEffect(() => {
    setRepo((now) => (repos.includes(now) ? now : repos[0] ?? ""));
  }, [names]);

  // The repo's documents, read when a repo is chosen. A failed read says why, and the path is typed instead.
  const listed = useData(repo ? api.specFiles(repo) : null);
  const files = listed.data?.files.map((f) => f.path) ?? null;
  const complete = listed.data?.complete ?? true;
  const listError = files ? null : listed.error;

  // The file picked, read through the store, now and again at each pick. One picked in another repo is that
  // repo's, and is not read here.
  const asking = picked && picked.repo === repo ? picked : null;
  const file = useAsked(asking ? api.specFileText(asking.repo, asking.path) : null, asking?.at ?? 0);
  // Reading until the file is the specification, which is a render after the answer lands.
  const reading = asking && !file.error ? asking.path : null;
  useEffect(() => {
    if (!file.data) return;
    setPicked(null);
    onLoaded(specOf(repo, file.data));
    // The answer alone decides: the form's own changes load nothing again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file.data]);

  function read(path: string) {
    if (path.trim()) setPicked({ repo, path: path.trim(), at: Date.now() });
  }

  if (!repos.length) return <Text size="sm" c="dimmed" data-testid="spec-needs-repo">Choose the goal's repository first.</Text>;
  const typedPath = (
    <TextInput
      label={listError ? "File in the repo" : "Or its path"}
      description={listError ? undefined : "For a file the list does not show."}
      placeholder="docs/exports-prd.md"
      value={typed}
      onChange={(e) => setTyped(e.currentTarget.value)}
      onBlur={() => void read(typed)}
      onKeyDown={(e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        void read(typed);
      }}
    />
  );
  return (
    <Stack gap="sm">
      {repos.length > 1 && (
        <RepoPick one label="Repository" offered={repos} value={[repo]} onChange={(v) => v[0] && setRepo(v[0])} />
      )}
      {listError ? (
        <>
          {typedPath}
          <Text size="xs" c="orange">The repo's files could not be listed, so type the file's path exactly: {listError}</Text>
        </>
      ) : (
        <Select
          label="File in the repo"

          searchable
          disabled={files === null || !!reading}
          placeholder={files === null ? "Reading the repo's files…" : files.length === 0 ? "This repo has no Markdown or text file" : "Choose a file, or type to search"}
          nothingFoundMessage="No file matches"
          value={null}
          onChange={(path) => path && void read(path)}
          data={files ?? []}
          maxDropdownHeight={280}
          comboboxProps={{ position: "bottom", middlewares: { flip: false } }}
        />
      )}
      {!listError && files !== null && !complete && typedPath}
      {reading && <Group gap="xs"><Loader size="xs" /><Text size="sm" c="dimmed">Reading {reading}.</Text></Group>}
      {asking && file.error && <ReadFailed what={asking.path} error={file.error} more={file.more} />}
    </Stack>
  );
}

// Plan a goal from a specification, for work that has no issues yet. Its three sources, the likeliest first: a
// Markdown or text file in one of the goal's repos, an issue of the goal's tracker whose description is the
// specification (a Jira epic), or a file loaded from this machine. The planner breaks it down into tasks sized
// for one pull request each. New goal's checkbox says whether they are created under one epic.
export function SpecField({ value, onChange, repos = [], tracker, project, asksProject = false, untracked = false, parentAsked = false, parent = "", onParent, open = false, starts = "repo", stop = null }: {
  value: GoalSpec | null;
  onChange: (spec: GoalSpec | null) => void;
  // The goal's repos, owner/name: where a file is picked from, and the scope of GitHub's issues.
  repos?: string[];
  // The goal's tracker, and its project where the tracker has projects: where the issue is picked from.
  tracker?: string;
  project?: string;
  asksProject?: boolean;
  // The goal has no tracker, so no issue to plan from.
  untracked?: boolean;
  // The tracker has parents (Jira): the issue picked here is also where the plan's tasks are created, and it
  // can be that without being the specification.
  parentAsked?: boolean;
  parent?: string;
  onParent?: (ref: string) => void;
  // The form asked for a spec, so the choices are shown without a click on the heading.
  open?: boolean;
  // Which source is chosen at first.
  starts?: From;
  // The stage the goal stops after, which says what the box's title promises.
  stop?: Stage | null;
}) {
  const title = documentTitle(stop);
  const [error, setError] = useState<string | null>(null);
  const [opened, setOpened] = useState(false);
  const [from, setFrom] = useState<From>(starts);
  const fromIssue = !!value && "ref" in value;
  // Open once it holds something, so what the goal will be planned from is never out of sight.
  const shown = opened || open || !!value || !!parent;
  const loaded = value && "text" in value ? value : null;
  // The issue picked: the goal's parent where its tracker has parents, else the specification's own.
  const issue = parentAsked ? parent : fromIssue ? (value as { ref: string }).ref : "";
  const source: From = fromIssue || (parent && !loaded) ? "issue" : from;

  async function load(file: File | null) {
    setError(null);
    if (!file) return onChange(null);
    let text: string;
    try {
      text = await read(file);
    } catch {
      return setError(`${file.name} could not be read. Choose it again, or save it as plain text first.`);
    }
    if (!text.trim()) return setError(`${file.name} is empty. Choose the file that holds the specification.`);
    if (text.includes("\u0000")) return setError(`${file.name} is not a text file. Save the specification as Markdown or plain text, then choose that file.`);
    if (text.length > SPEC_MAX_CHARS) {
      return setError(`${file.name} is ${number(text.length)} characters, and the limit for a specification is ${number(SPEC_MAX_CHARS)}. Split it into one file per goal.`);
    }
    onChange({ name: file.name, text, source: "upload" });
  }

  function pick(ref: string) {
    if (parentAsked) onParent?.(ref);
    onChange(ref ? { ref, source: "issue" } : null);
  }

  function choose(next: string) {
    setError(null);
    setFrom(next as From);
    // One source at a time: leaving the issue lets go of it, as the specification and as the tasks' parent.
    if (next !== "issue" && (fromIssue || parent)) pick("");
  }

  const scope = { ...(project ? { project } : {}), ...(repos.length ? { repos: repos.join(",") } : {}) };
  const waiting = asksProject ? (project ? undefined : "Choose the project above first") : repos.length ? undefined : "Choose a repository above first";

  return (
    <Paper maw={720} mb="lg" data-testid="spec-field">
      <Stack gap="sm">
        {/* Folded to one line until asked for, like the label helper beside it: the form below stays in view. */}
        <UnstyledButton onClick={() => setOpened((now) => !now)} aria-expanded={shown} aria-label={title}>
          <Group gap="sm" wrap="nowrap" align="flex-start">
            {shown ? <IconChevronDown size={18} style={{ flexShrink: 0, marginTop: 4 }} /> : <IconChevronRight size={18} style={{ flexShrink: 0, marginTop: 4 }} />}
            <div>
              <Title order={2} size="h4">{title}</Title>
            </div>
          </Group>
        </UnstyledButton>
        {shown && (
          <>
            {loaded ? (
              <Text size="sm" data-testid="spec-loaded">
                {loaded.name}, {number(loaded.text.length)} characters.{" "}
                <Anchor component="button" type="button" size="sm" onClick={() => onChange(null)}>Remove</Anchor>
              </Text>
            ) : (
              <>
                <SegmentedControl
                  aria-label="Where the specification is"
                  value={source}
                  onChange={choose}
                  data={[
                    { value: "repo", label: "A file in the repo" },
                    ...(untracked ? [] : [{ value: "issue", label: "An epic or issue" }]),
                    { value: "upload", label: "Upload a file" },
                  ]}
                />
                {source === "repo" && <RepoFile repos={repos} onLoaded={onChange} />}
                {source === "issue" && tracker && (
                  <>
                    <ChoiceField
                      scheme={tracker}
                      name="parent"
                      label="Epic or issue"
                      help="Its description is the document, and the plan's tasks go under it."
                      required={false}
                      value={issue}
                      onChange={pick}
                      scope={scope}
                      waiting={waiting}
                    />
                    {parentAsked && parent && (
                      <Checkbox
                        label="Plan the goal from its description"
                        description="Off: the tasks still go under it, and the planner plans them from the goal's own description."
                        checked={fromIssue}
                        onChange={(e) => onChange(e.currentTarget.checked ? { ref: parent, source: "issue" } : null)}
                      />
                    )}
                  </>
                )}
                {source === "upload" && (
                  <FileInput
                    label="Specification file"

                    placeholder="Choose a .md or .txt file"
                    accept=".md,.markdown,.txt,text/markdown,text/plain"
                    clearable
                    value={null}
                    onChange={(file) => void load(file)}
                  />
                )}
              </>
            )}
            {error && <Text size="sm" c="red" role="alert">{error}</Text>}
          </>
        )}
      </Stack>
    </Paper>
  );
}
