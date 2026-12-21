import { pageCommand, type Command } from "../../commands";
import { HEALTH } from "./healthCommands";

// What a sysadmin does besides opening a page, which a navigation entry does already: a System health
// problem's buttons (healthCommands.ts). The sends of the sysadmin pages' forms are named by their pages' entries
// (index.tsx), and by the Invites command below.
// Invites is a tab of the Users page: its command opens the tab and names the tab's sends.
export const commands: Command[] = [
  ...Object.values(HEALTH),
  pageCommand({ label: "Invites", to: "/sysadmin/users?tab=invites", area: "invites", names: ["setInviteDomains", "saveInviteEmail", "resetInviteEmail"] }),
];
