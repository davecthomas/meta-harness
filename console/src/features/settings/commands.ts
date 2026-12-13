import { pageCommand, type Command } from "../../commands";

// The Settings page has no entry in the navigation: the account menu opens it. Its command is declared here.
export const commands: Command[] = [pageCommand({ label: "Settings", to: "/settings" })];
