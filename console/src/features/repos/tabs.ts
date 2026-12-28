import { useSearchParams } from "react-router-dom";
import { useAccess, type Area } from "../../access";

export interface RepoTab {
  value: "health" | "activity" | "adr" | "settings";
  label: string;
  // says and phrases: what the tab shows and what a person says to open it (speech/pages.ts).
  says: string;
  phrases: string[];
  to: string;
  // The area of the access table the tab shows (access.ts): it shows to whoever reads it.
  area?: Area;
}

// The Repos page's tabs, each with its own address. The page and the menu under Repos both draw this list.
// The registry's settings are the repos configuration kind: whoever reads it sees them, and only a sysadmin changes
// them. A user sets their own checks for a repo on their Settings page.
export const TABS: RepoTab[] = [
  { value: "health", label: "Health", says: "How well each repo builds and passes its checks.", phrases: ["show repo health", "are the repos healthy", "open the repo health tab", "which repos are failing"], to: "/repos" },
  { value: "activity", label: "Activity", says: "Recent work on each repo.", phrases: ["show repo activity", "what happened in the repos", "open the repo activity tab", "list recent repo work"], to: "/repos?tab=activity" },
  { value: "adr", label: "ADR", says: "The architecture decision records each repo keeps.", phrases: ["show the decision records", "open the ADR tab", "what did we decide about the architecture", "list the architecture decisions"], to: "/repos?tab=adr" },
  { value: "settings", label: "Settings", says: "The registry's settings for each repo.", phrases: ["show the repo settings", "open the repo settings tab", "change a repo's settings", "edit the repo registry"], to: "/repos?tab=settings", area: "repos" },
];

// The tabs the signed-in person may open, and the one the address names: the first when it names none of them.
export function useRepoTabs(): { tabs: RepoTab[]; tab: RepoTab } {
  const access = useAccess();
  const [params] = useSearchParams();
  const tabs = TABS.filter((t) => !t.area || access.reads(t.area));
  return { tabs, tab: tabs.find((t) => t.value === params.get("tab")) ?? tabs[0] };
}
