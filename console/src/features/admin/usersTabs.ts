// Created by Muxxy in run t-2f80b4e7b193:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Area } from "../../access";

// The Users page's tabs, each with the area of the access table it shows. The page draws them (UsersPage.tsx) and the
// pages list says what each shows (speech/pages.ts).
export interface UsersTab {
  value: "users" | "invites" | "activity";
  label: string;
  area: Area;
  says: string;
  phrases: string[];
}

export const USERS_TABS: UsersTab[] = [
  { value: "users", label: "Users", area: "users", says: "Everyone with an account, with their role and status.", phrases: ["list the users", "show every account", "open the users tab", "change someone's role"] },
  { value: "invites", label: "Invites", area: "invites", says: "The invites sent and the domains that may be invited.", phrases: ["show the invites", "invite someone", "open the invites tab", "who is still invited"] },
  { value: "activity", label: "User activity", area: "user_activity", says: "What each person did in the console lately.", phrases: ["show user activity", "what are people doing", "open the activity tab for users", "who was active lately"] },
];
