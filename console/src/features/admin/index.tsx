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
    { section: "Admin", label: "User statistics", says: "How many people use Muxxy and how much they do.", phrases: ["show user statistics", "how many people use Muxxy", "open the usage numbers", "go to user stats"], to: "/sysadmin", icon: IconChartBar, area: "user_statistics" },
    { section: "Admin", label: "Users", says: "The people who may use the console, their invites and their activity.", phrases: ["show the users", "who has access", "open user management", "list everyone who uses Muxxy"], to: "/sysadmin/users", icon: IconUsers, area: USERS_PAGE, names: ["inviteUser", "setUserRole", "deprovisionUser", "markInviteSent", "trustStartOver", "trustMarkReverted", "trustRemoveMark"] },
    { section: "Admin", label: "Privacy and terms", says: "The privacy and terms pages that people see, which an admin can edit.", phrases: ["open privacy and terms", "edit the privacy page", "show the terms of use", "change the terms"], to: "/sysadmin/pages", icon: IconShieldLock, area: "public_pages", names: ["savePublicPage", "resetPublicPage", "previewPublicPage"] },
    { section: "Admin", label: "Deploys", says: "The deploys of Muxxy to production and how each one went.", phrases: ["show the deploys", "what was deployed", "open deploy history", "did the last deploy work"], to: "/sysadmin/deploys", icon: IconRocket, area: "deploys" },
    { section: "Admin", label: "Muxxy Health", says: "The problems Muxxy found in itself and what is being done about them.", phrases: ["show Muxxy health", "what is broken", "open system health", "are there any problems"], to: "/sysadmin/health", icon: IconHeartbeat, area: HEALTH_PAGE, names: ["dismissProblem", "undismissProblem", "setProblemKind"] },
    { section: "Admin", label: "Logs", says: "The service logs, for finding what went wrong.", phrases: ["show the logs", "open the service logs", "let me read the logs", "go to logs"], to: "/sysadmin/logs", icon: IconFileText, area: "logs" },
    { section: "Admin", label: "Audit", says: "The record of who changed which setting and when.", phrases: ["show the audit", "who changed a setting", "open the audit trail", "list recent changes to settings"], to: "/sysadmin/audit", icon: IconHistory, area: "audit_changes" },
    { section: "Admin", label: "Reviewer findings", says: "What the reviewers found in pull requests and how each finding ended.", phrases: ["show reviewer findings", "what did the reviewers find", "open review findings", "list the review comments"], to: "/sysadmin/reviewers", icon: IconScale, area: "reviewers" },
    { section: "Admin", label: "Costs", says: "What Muxxy spent on models and services, by day and by user.", phrases: ["show the costs", "how much have we spent", "open the cost report", "what is the model bill"], to: "/sysadmin/costs", icon: IconCoin, area: "costs" },
    { section: "Admin", label: "Scale and cost", says: "The capacity Muxxy runs on and what that capacity costs.", phrases: ["show scale and cost", "how big is the system", "open the capacity page", "what does the infrastructure cost"], to: "/sysadmin/scale", icon: IconAdjustmentsHorizontal, area: "scale" },
    { section: "Admin", label: "Google Cloud", says: "The Google Cloud resources Muxxy runs on.", phrases: ["show google cloud", "open the cloud page", "what runs in the cloud", "list the cloud resources"], to: "/sysadmin/cloud", icon: IconCloud, area: "cloud" },
  ],
  commands,
};
