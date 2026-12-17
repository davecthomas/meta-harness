import { useState } from "react";
import { Paper, Stack, Text, Title } from "@mantine/core";
import { api, type UserSettings } from "../../api";
import { InlineField } from "../../components/InlineField";
import { RepoPick } from "../goals/RepoPick";
import { Facts } from "../../components/ui";
import { useData } from "../../data";
import type { Run } from "../../action";

type Mine = NonNullable<UserSettings["overrides"]["repos"]>[string];

// The check on a merge that says a change is deployed, picked from the checks that ran on the repo's newest
// commit. A saved one that no longer runs there is offered and marked. When the checks cannot be read, the
// field says why and takes a typed name.
function DeployCheck({ repo, value, fallback, onCommit }: { repo: string; value: string | null; fallback: string; onCommit: (v: string | null, run: Run) => Promise<void> }) {
  const { data: found, error: unread } = useData(api.repoChecks(repo));
  const checks = found ? (found.checks ?? []) : null;
  const shared = { label: `Deploy job of ${repo}`, empty: fallback ? `${fallback}, the default` : "None, the default", showSaved: true };
  if (checks === null) {
    return (
      <Stack gap={2}>
        <InlineField kind="text" value={value} placeholder="The check's name" {...shared} onCommit={(v, run) => onCommit(v || null, run)} />
        {unread && <Text size="xs" c="orange" data-testid="my-deploy-check-unread">{unread}</Text>}
      </Stack>
    );
  }
  const gone = value !== null && value !== "" && !checks.includes(value);
  const data = [...(gone ? [{ value: value as string, label: `${value} (did not run on the newest commit)` }] : []), ...checks];
  return <InlineField kind="select" value={value} data={data} clearable searchable placeholder="Pick a check" {...shared} onCommit={onCommit} />;
}

// The signed-in user's own settings for a repo: the checks to run and the check that says a change is
// deployed. The sysadmin's registry gives the default, and a user sets their own for a repo they work in.
export function RepoSettings({ settings, repos, defaults, save }: {
  settings: UserSettings;
  // The repos the user can name on a goal, in the order Muxxy lists them (most recently used first).
  repos: string[];
  // The registry's settings for each repo it lists, by name in lower case.
  defaults: Record<string, { default_checks: string[]; deploy_check: string }>;
  // Saves one change, its send through the field's `run`.
  save: (change: (s: UserSettings) => UserSettings, run: Run) => Promise<void>;
}) {
  const mineAll = settings.overrides?.repos ?? {};
  const names = [...new Set([...repos, ...Object.keys(mineAll)])];
  const [picked, setPicked] = useState("");
  const repo = picked || names[0] || "";
  if (!repo) return null;
  const key = repo.toLowerCase();
  const mine: Mine = mineAll[key] ?? { default_checks: null, deploy_check: null };
  const listed = defaults[key] ?? { default_checks: [], deploy_check: "" };
  const set = (fields: Partial<Mine>, run: Run) =>
    save((s) => ({ ...s, overrides: { ...s.overrides, repos: { ...(s.overrides?.repos ?? {}), [key]: { ...mine, ...fields } } } }), run);
  return (
    <Paper p="md" withBorder maw={720} mb="lg" data-testid="my-repo-settings">
      <Title order={2} size="h4">Repo settings</Title>
      <Text size="sm" c="dimmed" mb="sm">These apply to your goals only. They replace the sysadmin's settings for the repo.</Text>
      <RepoPick one label="Repo" offered={names} value={[repo]} onChange={(v) => v[0] && setPicked(v[0])} />
      <div style={{ height: "var(--mantine-spacing-sm)" }} />
      <Facts
        items={[
          [
            "Checks to run",
            <InlineField
              kind="tags"
              label={`Checks to run in ${repo}`}
              value={mine.default_checks ?? []}
              empty={listed.default_checks.length ? `${listed.default_checks.join(", ")}, the default` : "None, the default"}
              placeholder="A command, then Enter"
              showSaved
              onCommit={(v, run) => set({ default_checks: v.length ? v : null }, run)}
            />,
            "The commands that must pass before a change in this repo counts as done.",
          ],
          ["Deploy job", <DeployCheck repo={repo} value={mine.deploy_check} fallback={listed.deploy_check} onCommit={(v, run) => set({ deploy_check: v }, run)} />, "The check that tells Muxxy a merged change is live."],
        ]}
      />
    </Paper>
  );
}
