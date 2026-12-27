import { useSearchParams } from "react-router-dom";
import { useAccess, type Area } from "../../access";

export interface RepoTab {
  value: "health" | "activity" | "adr" | "settings";
  label: string;
  to: string;
  // The area of the access table the tab shows (access.ts): it shows to whoever reads it.
  area?: Area;
}

// The Repos page's tabs, each with its own address. The page and the menu under Repos both draw this list.
// The registry's settings are the repos configuration kind: whoever reads it sees them, and only a sysadmin changes
// them. A user sets their own checks for a repo on their Settings page.
const TABS: RepoTab[] = [
  { value: "health", label: "Health", to: "/repos" },
  { value: "activity", label: "Activity", to: "/repos?tab=activity" },
  { value: "adr", label: "ADR", to: "/repos?tab=adr" },
  { value: "settings", label: "Settings", to: "/repos?tab=settings", area: "repos" },
];

// The tabs the signed-in person may open, and the one the address names: the first when it names none of them.
export function useRepoTabs(): { tabs: RepoTab[]; tab: RepoTab } {
  const access = useAccess();
  const [params] = useSearchParams();
  const tabs = TABS.filter((t) => !t.area || access.reads(t.area));
  return { tabs, tab: tabs.find((t) => t.value === params.get("tab")) ?? tabs[0] };
}
