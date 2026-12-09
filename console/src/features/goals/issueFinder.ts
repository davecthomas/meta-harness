// The issue picker's reads: the open issues it keeps, issues by key, and a search of descriptions
// (planner/issue_finder.py).

import { useEffect, useState } from "react";
import { call, query } from "../../client";
import { errorText } from "../../components/ReadFailed";
import { sourceQuery, type IssueSource } from "../trackers/api";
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

export interface FoundKey {
  key: string;
  issue: FoundIssue | null;
  // Why it cannot be picked; empty when it can.
  why: string;
}

const BASE = "/v1/trackers/issues";
const of = (repos: string[], source?: IssueSource) => ({ repos: repos.join(","), ...sourceQuery(source) });

export const finder = {
  list: (repos: string[], source?: IssueSource) => call<IssueList>(`${BASE}/list` + query(of(repos, source))),
  search: (q: string, repos: string[], source?: IssueSource) =>
    call<{ issues: FoundIssue[]; more: boolean; superseded: boolean; error: string }>(`${BASE}/search` + query({ q: q.slice(0, 200), ...of(repos, source) })),
  find: (keys: string[], repos: string[], source?: IssueSource) =>
    call<{ found: FoundKey[] }>(`${BASE}/find` + query({ keys: keys.join(","), ...of(repos, source) })),
};

// What a paste of keys comes to, checked as the picker checks one: the issues a goal can take, by the key they
// were read by, and why each other key gives none. An issue held by another goal can't be taken; goalId is the
// goal being added to, whose own issues can.
export interface ReadKeys {
  found: FoundKey[];
  taken: { key: string; issue: FoundIssue }[];
  why: string[];
}

// links: the links the keys were read from, by key. The service is sent the link, which tells it the site.
export async function readKeys(keys: string[], repos: string[], source?: IssueSource, goalId?: string, links: Record<string, { link: string }> = {}): Promise<ReadKeys> {
  try {
    const { found } = await finder.find(keys.map((key) => links[key]?.link ?? key), repos, source);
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

// The lists read since the page loaded, so opening the picker again shows one at once and reads it again
// behind it. At most KEPT_MOST are kept.
const kept = new Map<string, IssueList>();
const KEPT_MOST = 10;
export const forgetIssueLists = () => kept.clear();
window.addEventListener("mh:signed-out", forgetIssueLists);

// The open issues to pick from, read when the picker opens. null until the first read. failed: why the newest
// read failed, whether or not older issues are still shown. again: read them once more.
export function useOpenIssues(opened: boolean, repos: string[], source?: IssueSource) {
  const key = JSON.stringify(of(repos, source));
  const [read, setRead] = useState<{ key: string; list: IssueList | null; failed: string }>({ key: "", list: null, failed: "" });
  const [tries, setTries] = useState(0);
  useEffect(() => {
    if (!opened || !repos.length) return;
    let stale = false;
    setRead({ key, list: kept.get(key) ?? null, failed: "" });
    finder.list(repos, source).then(
      (list) => {
        if (!kept.has(key) && kept.size >= KEPT_MOST) kept.delete(kept.keys().next().value!);
        kept.set(key, list);
        if (!stale) setRead({ key, list, failed: list.error });
      },
      (err) => !stale && setRead({ key, list: kept.get(key) ?? null, failed: errorText(err) }),
    );
    return () => {
      stale = true;
    };
    // The repos and source by what they say.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opened, key, tries]);
  const now = read.key === key ? read : { list: null, failed: "" };
  return { list: now.list, failed: now.failed, again: () => setTries((n) => n + 1) };
}

export const PAUSE_MS = 300;

// The issues whose description has the typed words, asked for once the typing pauses. An answer for older text
// is dropped, and the service ends a person's older search when their newer one arrives.
export function useDescriptions(opened: boolean, text: string, repos: string[], source?: IssueSource) {
  const key = JSON.stringify([text, of(repos, source)]);
  const none = { key: "", issues: [] as FoundIssue[], more: false, failed: "" };
  const [found, setFound] = useState(none);
  const wanted = opened && repos.length > 0 && text.length > 1;
  useEffect(() => {
    if (!wanted) return;
    let stale = false;
    const pause = setTimeout(() => {
      finder.search(text, repos, source).then(
        (r) => !stale && setFound({ key, issues: r.issues, more: r.more, failed: r.superseded ? "another search took its place. Change the text to search again" : r.error }),
        (err) => !stale && setFound({ ...none, key, failed: errorText(err) }),
      );
    }, PAUSE_MS);
    return () => {
      stale = true;
      clearTimeout(pause);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wanted, key]);
  const now = wanted && found.key === key ? found : none;
  return { ...now, searching: wanted && found.key !== key };
}
