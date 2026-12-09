import { useCallback, useEffect, useState } from "react";
import { api, type RepoHealth, type ReposHealth } from "../../api";
import { useWorkChanged } from "../goals/goalSync";
import { heldBy } from "../../components/Outside";
import { errorText } from "../../components/ReadFailed";
import { notMoved } from "../../client";

// Every repo's health, read once and shared by whatever shows it: the Repos page, the sidebar's count and the
// marker beside a repo. It is read again when the work changes (goalSync's WORK_CHANGED), so they move together.
let kept: ReposHealth | null = null;
let reading: Promise<ReposHealth> | null = null;
const HEARD = "mh:repos-health";

function read(): Promise<ReposHealth> {
  reading ??= notMoved(api.reposHealth()).then(
    (found) => {
      // An answer that is not the health list (an older planner during a deploy) is read as no repos.
      const repos = Array.isArray(found?.repos) ? found.repos.filter((r) => typeof r?.repo === "string") : [];
      // The count is the planner's own, less any base an outside system held: that one's checks run again
      // once the system is back, and it asks nothing (components/Outside.tsx). The entries the planner marks
      // failing and unheld bound it, so a held base is left out whether or not the planner counted it.
      const unheld = repos.filter((r) => r.base?.state === "failing" && !heldBy(r)).length;
      kept = { repos, failing: typeof found?.failing === "number" ? Math.min(found.failing, unheld) : unheld };
      reading = null;
      window.dispatchEvent(new CustomEvent(HEARD));
      return kept;
    },
    (err) => {
      reading = null;
      throw err;
    },
  );
  return reading;
}

// Every repo's health for a reader that is no component: the reading kept, or a first one. A read that fails
// is no repos, since whoever asks this way only adds to what it draws.
export function repoHealthNow(): Promise<RepoHealth[]> {
  return kept ? Promise.resolve(kept.repos) : read().then((found) => found.repos, () => []);
}

// What a test starts from: nothing kept.
export function forgetRepoHealth(): void {
  kept = null;
  reading = null;
}

export function useReposHealth(): { health: ReposHealth | null; error: string | null; reload: () => void } {
  const [health, setHealth] = useState<ReposHealth | null>(kept);
  const [error, setError] = useState<string | null>(null);
  const reload = useCallback(() => {
    read().then(
      () => setError(null),
      (err) => setError(errorText(err)),
    );
  }, []);
  useEffect(() => {
    const heard = () => setHealth(kept);
    window.addEventListener(HEARD, heard);
    if (!kept) reload();
    return () => window.removeEventListener(HEARD, heard);
  }, [reload]);
  useWorkChanged(reload);
  return { health, error, reload };
}

export const healthOf = (health: ReposHealth | null, repo: string): RepoHealth | undefined =>
  health?.repos.find((r) => r.repo.toLowerCase() === repo.toLowerCase());

// A repo's checks on its default branch in a few words: "Checks pass on the default branch", or "3 checks fail on main". Empty
// when they have not run on its newest commit.
export function baseWords(repo: RepoHealth | undefined): string {
  if (!repo?.base || heldBy(repo)) return "";
  const n = repo.base.failing.length;
  return n ? `${n} check${n === 1 ? " fails" : "s fail"} on the default branch` : "Checks pass on the default branch";
}
