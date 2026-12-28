import { IconGitBranch } from "@tabler/icons-react";
import { FailingCount } from "./RepoMarker";
import { RepoMenu } from "./RepoMenu";
import { ReposPage } from "./ReposPage";
import type { Feature } from "../types";

// Repos: how each repo's own checks and deploy stand, its pull requests, and the settings Muxxy keeps for it.
export const feature: Feature = {
  routes: [{ path: "/repos", element: <ReposPage /> }],
  nav: [{ section: "Operate", label: "Repos", says: "The repos Muxxy works on, with their health, activity and settings.", phrases: ["show the repos", "open repositories", "list my repos", "go to the repos page"], to: "/repos", icon: IconGitBranch, history: RepoMenu, last: true, badge: FailingCount }],
};
