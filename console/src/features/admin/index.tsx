import { Navigate, useLocation, useParams } from "react-router-dom";
import { IconAdjustmentsHorizontal, IconChartBar, IconCloud, IconCoin, IconFileText, IconHeartbeat, IconHistory, IconRocket, IconScale, IconShieldLock, IconUsers } from "@tabler/icons-react";
import { UsersPage } from "./UsersPage";
import { AuditPage, CloudPage, DeploysPage } from "./AdminPages";
import { CostsPage } from "./CostsPage";
import { MuxxyHealth } from "./HealthBrief";
import { LogsPage } from "./LogsPage";
import { PublicPagesPage } from "./PublicPages";
import { ReviewersPage } from "./ReviewersPage";
import { ScalePage } from "./ScalePage";
import { UserStatsPage } from "./UserStatsPage";
import { commands } from "./commands";
import { Holds } from "../../access";
import type { Feature } from "../types";

// The sysadmin console, at /sysadmin: user statistics, and every page about the deployment. Each names the area of the
// access table it shows (access.ts): a user and a Muxxy dev open the ones they read, which draw nothing that changes
// anything. What is a user's own (their keys, GitHub connection, trackers and defaults) is in Settings.
// These pages were once under /admin, and a link to one of those still arrives.
function FromAdmin() {
  const { page } = useParams();
  const { search } = useLocation();
  return <Navigate to={`/sysadmin/${page ?? ""}${search}`} replace />;
}

// The Users page has a tab for each area it holds (UsersPage.tsx). The route and the menu entry share this one list.
const USERS_PAGE = ["users", "invites"] as const;
// Muxxy Health shows the problems to whoever reads them, and the brief to everyone else (HealthBrief.tsx).
const HEALTH_PAGE = ["health", "health_brief"] as const;

export const feature: Feature = {
  routes: [
    { path: "/sysadmin", element: <UserStatsPage />, area: "user_statistics" },
    { path: "/sysadmin/users", element: <UsersPage />, area: USERS_PAGE },
    // Invites is a tab of Users. Old links land on it.
    { path: "/sysadmin/invites", element: <Navigate to="/sysadmin/users?tab=invites" replace /> },
    { path: "/sysadmin/pages", element: <PublicPagesPage />, area: "public_pages" },
    // Each thing has one place. Repositories are under Configuration, and the kill switch is in the header of
    // every page: the addresses these once had lead there.
    { path: "/admin/repos", element: <Navigate to="/config?kind=repos" replace /> },
    { path: "/admin/kill-switch", element: <Navigate to="/" replace /> },
    { path: "/sysadmin/deploys", element: <DeploysPage />, area: "deploys" },
    { path: "/sysadmin/health", element: <MuxxyHealth />, area: HEALTH_PAGE },
    { path: "/sysadmin/logs", element: <LogsPage />, area: "logs" },
    { path: "/sysadmin/audit", element: <AuditPage />, area: "audit_changes" },
    { path: "/sysadmin/cloud", element: <CloudPage />, area: "cloud" },
    { path: "/sysadmin/costs", element: <CostsPage />, area: "costs" },
    { path: "/sysadmin/scale", element: <Holds area="scale"><ScalePage /></Holds>, area: "scale" },
    { path: "/sysadmin/reviewers", element: <ReviewersPage />, area: "reviewers" },
    { path: "/admin", element: <Navigate to="/sysadmin" replace /> },
    { path: "/admin/:page", element: <FromAdmin /> },
  ],
  // names: the sends each page's forms run (commands.ts Command.names).
  nav: [
    { section: "Admin", label: "User statistics", to: "/sysadmin", icon: IconChartBar, area: "user_statistics" },
    { section: "Admin", label: "Users", to: "/sysadmin/users", icon: IconUsers, area: USERS_PAGE, names: ["inviteUser", "setUserRole", "deprovisionUser", "markInviteSent", "trustStartOver", "trustMarkReverted", "trustRemoveMark"] },
    { section: "Admin", label: "Privacy and terms", to: "/sysadmin/pages", icon: IconShieldLock, area: "public_pages", names: ["savePublicPage", "resetPublicPage", "previewPublicPage"] },
    { section: "Admin", label: "Deploys", to: "/sysadmin/deploys", icon: IconRocket, area: "deploys" },
    { section: "Admin", label: "Muxxy Health", to: "/sysadmin/health", icon: IconHeartbeat, area: HEALTH_PAGE, names: ["dismissProblem", "undismissProblem", "setProblemKind"] },
    { section: "Admin", label: "Logs", to: "/sysadmin/logs", icon: IconFileText, area: "logs" },
    { section: "Admin", label: "Audit", to: "/sysadmin/audit", icon: IconHistory, area: "audit_changes" },
    { section: "Admin", label: "Reviewer findings", to: "/sysadmin/reviewers", icon: IconScale, area: "reviewers" },
    { section: "Admin", label: "Costs", to: "/sysadmin/costs", icon: IconCoin, area: "costs" },
    { section: "Admin", label: "Scale and cost", to: "/sysadmin/scale", icon: IconAdjustmentsHorizontal, area: "scale", names: ["costsRestart"] },
    { section: "Admin", label: "Google Cloud", to: "/sysadmin/cloud", icon: IconCloud, area: "cloud" },
  ],
  commands,
};
