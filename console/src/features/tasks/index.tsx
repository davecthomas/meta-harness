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
  pages: [
    {
      label: "A task",
      says: "One task: its timeline, terminal, changes, checks and spend.",
      phrases: ["show {task}", "open {task}", "go to {task}", "take me to {task}"],
      address: "/tasks/:task",
      takes: { task: { kind: "task" } },
    },
  ],
  nav: [{ section: "Operate", label: "Tasks", says: "Every task, with its status and what waits on you.", phrases: ["show the tasks", "list all tasks", "open the task list", "what tasks are running"], to: "/tasks", icon: IconListCheck, keys: "g t" }],
  commands,
};
