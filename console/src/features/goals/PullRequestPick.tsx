import { useEffect } from "react";
import { Select, Stack, Text, TextInput } from "@mantine/core";
import { api, type OpenPull } from "../../api";
import { useData } from "../../data";
import { ReadFailed } from "../../components/ReadFailed";

// The pull request a pull request goal works on: its repo, number, address and title.
export interface PullPick {
  repo: string;
  number: number;
  url: string;
  title: string;
}

// A pull request's address on GitHub, read into its repo and number; null for anything else.
export function pullOf(url: string, title = ""): PullPick | null {
  const found = /^https:\/\/github\.com\/([A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+)\/pull\/(\d+)$/.exec(url.trim());
  return found ? { repo: found[1], number: Number(found[2]), url: url.trim(), title } : null;
}

// An open pull request of a repo's as a goal picks it.
export const pickOf = (repo: string, { number, url, title }: OpenPull): PullPick => ({ repo, number, url, title });

// What a pull request is called in the list: its number, its title and who opened it.
const named = (pull: OpenPull): string => `#${pull.number} ${pull.title}${pull.author ? ` (${pull.author})` : ""}${pull.draft ? " · draft" : ""}`;

// The pull request a pull request goal reviews and fixes, picked from the repo's open pull requests as the person
// types (planner/pull_request_goal.py). One from a fork, or one Muxxy opened, shows with why it cannot be picked. A
// picked one the list no longer has stays, marked. While the list cannot be read, the field says why and takes a
// pull request's address typed in its place.
export function PullRequestPick({ repo, value, onChange }: { repo: string | undefined; value: PullPick | null; onChange: (next: PullPick | null) => void }) {
  const read = useData(repo ? api.repoPulls(repo) : null);
  const pulls = read.data?.pulls ?? null;
  // A pick from another repo is no pick once the repo changes.
  useEffect(() => {
    if (value && repo && value.repo.toLowerCase() !== repo.toLowerCase()) onChange(null);
  }, [repo, value, onChange]);
  if (!repo) return <Text size="sm" c="dimmed">Choose the repository in step 2 first.</Text>;
  if (!pulls && read.error) {
    return (
      <Stack gap={4}>
        <ReadFailed what={`the open pull requests of ${repo}`} error={read.error} more={read.more} />
        <TextInput
          label="Pull request"
          description="Paste the pull request's address."
          placeholder={`https://github.com/${repo}/pull/1`}
          defaultValue={value?.url ?? ""}
          onChange={(e) => onChange(pullOf(e.currentTarget.value))}
          data-testid="pull-typed"
        />
      </Stack>
    );
  }
  const gone = value && pulls !== null && !pulls.some((pull) => pull.url === value.url);
  const data = [
    ...(pulls ?? []).map((pull) => ({ value: pull.url, label: pull.offered ? named(pull) : `${named(pull)}: ${pull.why_not}`, disabled: !pull.offered })),
    ...(gone && value ? [{ value: value.url, label: `#${value.number} ${value.title} (not open now)` }] : []),
  ];
  return (
    <Stack gap={4}>
      <Select
        label="Pull request"
        withAsterisk
        searchable
        data={data}
        value={value?.url ?? null}
        placeholder={pulls === null ? "Reading the open pull requests…" : "Type its number or title"}
        nothingFoundMessage={pulls?.length ? "No open pull request matches." : `${repo} has no open pull request.`}
        onChange={(url) => {
          const pull = (pulls ?? []).find((p) => p.url === url);
          onChange(pull ? pickOf(repo, pull) : null);
        }}
        data-testid="pull-pick"
      />
      {gone && <Text size="xs" c="orange">This pull request is not open now. Pick an open one.</Text>}
    </Stack>
  );
}
