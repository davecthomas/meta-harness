import type { Command } from "../../commands";
import { HEALTH } from "./healthCommands";

// What a sysadmin does besides opening a page, which a navigation entry does already: a System health
// problem's buttons (healthCommands.ts). The sends of the sysadmin pages' forms are named by their pages' entries
// (index.tsx).
export const commands: Command[] = Object.values(HEALTH);
