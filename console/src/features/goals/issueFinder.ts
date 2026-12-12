// The issue picker's reads: the open issues it keeps, issues by key, and a search of descriptions
// (planner/issue_finder.py). Each is described in the goals feature's api.ts, and the store holds one copy of each
// (data.ts), so every part showing the same repos' issues shares it and hears what changes it.

import { useEffect, useState } from "react";
import { api } from "../../api";
import { errorText } from "../../components/ReadFailed";
import { fresh, readNow, useData } from "../../data";
import type { IssueSource } from "../trackers/api";
import { holderName } from "./holder";

export interface FoundIssue {
  ref: string;
  number: number;
  title: string;
  labels: string[];
  status: string;
  updated_at: string;
  // The repo a GitHub issue is in. Empty for one whose tracker names it only in the description.
  repo: string;
  held_by: string | null;
}

export interface IssueList {
  issues: FoundIssue[];
  // How long ago the tracker was read, and why the newest read failed when these are from the one before.
  age_seconds: number;
  error: string;
}

// The issues whose description has the typed words. more: there are others. superseded: a newer search of the
// same person's ended this one. error: why descriptions were not searched.
export interface DescriptionsFound {
  issues: FoundIssue[];
  more: boolean;
  superseded: boolean;
  error: string;
}

export interface FoundKey {
  key: string;
  issue: FoundIssue | null;
  // Why it cannot be picked; empty when it can.
  why: string;
}

// Issues by key, read now through the store: for a key the person typed whole or pasted. links: the links the
// keys were read from, by key. The service is sent the link, which tells it the site.
export const finder = {
  find: (keys: string[], repos: string[], source?: IssueSource, links: Record<string, { link: string }> = {}) =>
    fresh(api.issuesByKey(keys.map((key) => links[key]?.link ?? key), repos, source)),
};

// What a paste of keys comes to, checked as the picker checks one: the issues a goal can take, by the key they
// were read by, and why each other key gives none. An issue held by another goal can't be taken; goalId is the
// goal being added to, whose own issues can.
export interface ReadKeys {
  found: FoundKey[];
  taken: { key: string; issue: FoundIssue }[];
  why: string[];
}

export async function readKeys(keys: string[], repos: string[], source?: IssueSource, goalId?: string, links: Record<string, { link: string }> = {}): Promise<ReadKeys> {
  try {
    const { found } = await finder.find(keys, repos, source, links);
    const taken: ReadKeys["taken"] = [];
    const why: string[] = [];
    for (const { key, issue, why: reason } of found) {
      if (!issue || reason) why.push(reason || `${key} was not found`);
      else if (issue.held_by && issue.held_by !== goalId) why.push(`${key} is already in ${holderName(issue.held_by)}`);
      else taken.push({ key, issue });
    }
    return { found, taken, why };
  } catch (err) {
    return { found: [], taken: [], why: [`${keys.join(", ")} could not be read: ${errorText(err)}. Paste them again.`] };
  }
}

// The open issues to pick from, read when the picker opens. Opening it again shows the store's copy at once and
// reads it again behind it. null until the first read. failed: why the newest read failed, whether or not older
// issues are still shown. again: read them once more.
export function useOpenIssues(opened: boolean, repos: string[], source?: IssueSource) {
  const described = opened && repos.length ? api.openIssues(repos, source) : null;
  const { data, error } = useData(described);
  return { list: data, failed: error ?? data?.error ?? "", again: () => void (described && readNow(described)) };
}

export const PAUSE_MS = 300;

const SUPERSEDED = "another search took its place. Change the text to search again";

// The issues whose description has the typed words, asked for once the typing pauses. Only the answer for the
// text in the field shows, and the service ends a person's older search when their newer one arrives.
export function useDescriptions(opened: boolean, text: string, repos: string[], source?: IssueSource) {
  const described = opened && repos.length > 0 && text.length > 1 ? api.issueSearch(text, repos, source) : null;
  const path = described?.path ?? null;
  // The search the typing paused on.
  const [paused, setPaused] = useState<string | null>(null);
  useEffect(() => {
    if (!path) return;
    const pause = setTimeout(() => setPaused(path), PAUSE_MS);
    return () => clearTimeout(pause);
  }, [path]);
  const asked = path !== null && paused === path;
  const { data, error, loading, refreshing } = useData(asked ? described : null);
  // A search a newer one ended, shown again while the store reads it once more, is still being searched.
  const ended = !!data?.superseded;
  const searching = described !== null && (!asked || loading || (ended && refreshing));
  if (!asked || searching) return { issues: [] as FoundIssue[], more: false, failed: "", searching };
  return { issues: data?.issues ?? [], more: !!data?.more, failed: error ?? (ended ? SUPERSEDED : data?.error ?? ""), searching };
}
