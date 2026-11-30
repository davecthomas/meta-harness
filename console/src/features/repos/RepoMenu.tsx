import { useLocation } from "react-router-dom";
import { PageItem } from "../../components/NavTree";
import { useRepoTabs } from "./tabs";

// The Repos page's tabs, under Repos in the left pane.
export function RepoMenu() {
  const onPage = useLocation().pathname === "/repos";
  const { tabs, tab } = useRepoTabs();
  return <>{tabs.map((t) => <PageItem key={t.value} label={t.label} to={t.to} active={onPage && t === tab} />)}</>;
}
