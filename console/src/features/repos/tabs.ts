import { useSearchParams } from "react-router-dom";
import { useAdmin } from "../../components/Role";

export interface RepoTab {
  value: "health" | "activity" | "settings";
  label: string;
  to: string;
  admin?: boolean;
}

// The Repos page's tabs, each with its own address. The page and the menu under Repos both draw this list.
// The registry's settings are a sysadmin's to read and change. A user sets their own checks for a repo on
// their Settings page.
const TABS: RepoTab[] = [
  { value: "health", label: "Health", to: "/repos" },
  { value: "activity", label: "Activity", to: "/repos?tab=activity" },
  { value: "settings", label: "Settings", to: "/repos?tab=settings", admin: true },
];

// The tabs the signed-in person may open, and the one the address names: the first when it names none of them.
export function useRepoTabs(): { tabs: RepoTab[]; tab: RepoTab } {
  const admin = useAdmin();
  const [params] = useSearchParams();
  const tabs = TABS.filter((t) => admin || !t.admin);
  return { tabs, tab: tabs.find((t) => t.value === params.get("tab")) ?? tabs[0] };
}
