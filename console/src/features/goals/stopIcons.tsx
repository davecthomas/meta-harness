import type { ReactNode } from "react";
import { IconHandStop, IconPlaylistX } from "@tabler/icons-react";

// The moves a sysadmin has on another user's goal (StopGoal.tsx), and each one's icon.
export type Stops = "stop" | "cancel_tasks";
export const STOP_ICONS: Record<Stops, ReactNode> = { stop: <IconHandStop size={16} />, cancel_tasks: <IconPlaylistX size={16} /> };
