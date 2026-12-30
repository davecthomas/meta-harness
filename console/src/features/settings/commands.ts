import { pageCommand, type Command } from "../../commands";

// The Settings page has no entry in the navigation: the account menu opens it. Its command is declared here. It
// names the sends of the page's forms (your defaults, model keys, the GitHub connection, connected apps and the
// page where a person allows one), and those of the account menu beside it, which has no page of its own: View as
// a regular user and Sign out, with Sign in.
export const commands: Command[] = [
  pageCommand({
    label: "Settings",
    to: "/settings",
    names: ["saveSettings", "setModelKey", "removeModelKey", "githubConnect", "githubFinish", "githubChooseOwners", "githubDisconnect", "connectAllow", "connectCancel", "disconnectApp", "viewAs", "signIn", "signOut"],
  }),
];
