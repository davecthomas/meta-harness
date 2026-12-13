import { IconListCheck } from "@tabler/icons-react";
import { TaskPage } from "./TaskPage";
import { TasksPage } from "./TasksPage";
import { commands } from "./commands";
import type { Feature } from "../types";

export const feature: Feature = {
  routes: [
    { path: "/tasks", element: <TasksPage /> },
    { path: "/tasks/:taskId", element: <TaskPage /> },
  ],
  nav: [{ section: "Operate", label: "Tasks", to: "/tasks", icon: IconListCheck, keys: "g t" }],
  commands,
};
