import { Navigate, useLocation, useParams } from "react-router-dom";
import { IconAdjustmentsHorizontal, IconChartBar, IconCloud, IconCoin, IconFileText, IconHeartbeat, IconHistory, IconRocket, IconScale, IconShieldLock, IconUsers } from "@tabler/icons-react";
import { UsersPage } from "./UsersPage";
import { AuditPage, CloudPage, DeploysPage } from "./AdminPages";
import { CostsPage } from "./CostsPage";
import { HealthPage } from "./HealthPage";
import { LogsPage } from "./LogsPage";
import { PublicPagesPage } from "./PublicPages";
import { ReviewersPage } from "./ReviewersPage";
import { ScalePage } from "./ScalePage";
import { UserStatsPage } from "./UserStatsPage";
import { commands } from "./commands";
import type { Feature } from "../types";

// The sysadmin console, at /sysadmin: user statistics, and every page only the person who runs the deployment
// may open. What is a user's own (their keys, GitHub connection, trackers and defaults) is in Settings.
// These pages were once under /admin, and a link to one of those still arrives.
function FromAdmin() {
  const { page } = useParams();
  const { search } = useLocation();
  return <Navigate to={`/sysadmin/${page ?? ""}${search}`} replace />;
}

export const feature: Feature = {
  routes: [
    { path: "/sysadmin", element: <UserStatsPage /> , admin: true },
    { path: "/sysadmin/users", element: <UsersPage /> , admin: true },
    { path: "/sysadmin/pages", element: <PublicPagesPage /> , admin: true },
    // Each thing has one place. Repositories are under Configuration, and the kill switch is in the header of
    // every page: the addresses these once had lead there.
    { path: "/admin/repos", element: <Navigate to="/config?kind=repos" replace /> },
    { path: "/admin/kill-switch", element: <Navigate to="/" replace /> },
    { path: "/sysadmin/deploys", element: <DeploysPage /> , admin: true },
    { path: "/sysadmin/health", element: <HealthPage /> , admin: true },
    { path: "/sysadmin/logs", element: <LogsPage /> , admin: true },
    { path: "/sysadmin/audit", element: <AuditPage /> , admin: true },
    { path: "/sysadmin/cloud", element: <CloudPage /> , admin: true },
    { path: "/sysadmin/costs", element: <CostsPage /> , admin: true },
    { path: "/sysadmin/scale", element: <ScalePage /> , admin: true },
    { path: "/sysadmin/reviewers", element: <ReviewersPage /> , admin: true },
    { path: "/admin", element: <Navigate to="/sysadmin" replace /> },
    { path: "/admin/:page", element: <FromAdmin /> },
  ],
  // names: the sends each page's forms run (commands.ts Command.names).
  nav: [
    { section: "Admin", label: "User statistics", to: "/sysadmin", icon: IconChartBar, admin: true },
    {
      section: "Admin",
      label: "Users",
      to: "/sysadmin/users",
      icon: IconUsers,
      admin: true,
      names: ["inviteUser", "setUserRole", "deprovisionUser", "setInviteDomains", "saveInviteEmail", "resetInviteEmail"],
    },
    { section: "Admin", label: "Privacy and terms", to: "/sysadmin/pages", icon: IconShieldLock, admin: true, names: ["savePublicPage", "resetPublicPage", "previewPublicPage"] },
    { section: "Admin", label: "Deploys", to: "/sysadmin/deploys", icon: IconRocket, admin: true },
    { section: "Admin", label: "Muxxy Health", to: "/sysadmin/health", icon: IconHeartbeat, admin: true, names: ["dismissProblem", "undismissProblem", "setProblemKind"] },
    { section: "Admin", label: "Logs", to: "/sysadmin/logs", icon: IconFileText, admin: true },
    { section: "Admin", label: "Audit", to: "/sysadmin/audit", icon: IconHistory, admin: true },
    { section: "Admin", label: "Reviewer findings", to: "/sysadmin/reviewers", icon: IconScale, admin: true },
    { section: "Admin", label: "Costs", to: "/sysadmin/costs", icon: IconCoin, admin: true },
    { section: "Admin", label: "Scale and cost", to: "/sysadmin/scale", icon: IconAdjustmentsHorizontal, admin: true, names: ["costsRestart"] },
    { section: "Admin", label: "Google Cloud", to: "/sysadmin/cloud", icon: IconCloud, admin: true },
  ],
  commands,
};
