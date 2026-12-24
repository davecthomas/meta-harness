import { counted, moneyWhole } from "../../display";

// The words of the buttons that add and remove servers, which Scale and cost and the needs list share.

// "Add 1 server".
export const addWords = (count: number): string => `Add ${counted(count, "server")}`;
export const REMOVE_ONE = "Remove 1 server";
// "Raise the limit to $900".
export const raiseWords = (limit: number): string => `Raise the limit to ${moneyWhole(limit)}`;
// "Server 1", "Server 1 and Server 2", "Server 1, Server 2 and Server 3".
export const listed = (names: string[]): string =>
  names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
