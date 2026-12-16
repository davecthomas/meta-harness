// Created by the meta-harness in run t-985626e1477c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { StuckFollowUpsPage } from "./StuckFollowUpsPage";
import { commands } from "./commands";
import type { Feature } from "../../types";

export const feature: Feature = {
  routes: [{ path: "/trackers/stuck-follow-ups", element: <StuckFollowUpsPage /> }],
  nav: [],
  commands,
};
