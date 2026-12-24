// Every feature, in navigation order. A new feature adds one line here and nothing else outside its folder.
import { feature as overview } from "./overview";
import { feature as goals } from "./goals";
import { feature as plan } from "./plan";
import { feature as tasks } from "./tasks";
import { feature as repos } from "./repos";
import { feature as chatroom } from "./chatroom";
import { feature as performance } from "./performance";
import { feature as config } from "./config";
import { feature as admin } from "./admin";
import { feature as setup } from "./setup";
import { feature as settings } from "./settings";
import { feature as stuckFollowUps } from "./trackers/stuckFollowUps";
import { feature as github } from "./github";
import { feature as help } from "./help";
import { feature as speech } from "./speech";
import { commandsOf, type Command } from "../commands";
import type { Feature } from "./types";

export const FEATURES: Feature[] = [overview, goals, plan, tasks, repos, chatroom, performance, config, admin, setup, settings, stuckFollowUps, github, help, speech];

// Every command the features declare, with one for each navigation entry (commands.ts).
export const COMMANDS: Command[] = commandsOf(FEATURES);
