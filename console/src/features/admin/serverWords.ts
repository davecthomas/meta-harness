import type { Asks } from "../../commands";
import { counted, moneyWhole } from "../../display";

// The words of the buttons that add and remove servers and raise their limit, which Scale and cost and the needs list
// share.

// "Add 1 server".
export const addWords = (count: number): string => `Add ${counted(count, "server")}`;
export const REMOVE_ONE = "Remove 1 server";
// "Raise the limit to $900".
export const raiseWords = (limit: number): string => `Raise the limit to ${moneyWhole(limit)}`;

// A higher limit, and what it makes room for: how many more servers, with what they cost together per month. autoscale:
// whether Muxxy adds them by itself.
export interface Raise {
  limit: number;
  more?: number;
  usd_per_month?: number | null;
  autoscale?: boolean;
}

// What the button that raises the limit asks first.
export function raiseAsks({ limit, more, usd_per_month: cost, autoscale }: Raise): Asks {
  const adds = more && cost != null ? ` ${autoscale ? "Muxxy adds" : "You can then add"} ${counted(more, "server")}, for about ${moneyWhole(cost)} more per month.` : "";
  return { title: `${raiseWords(limit)}?`, says: `Added servers can cost up to ${moneyWhole(limit)} per month.${adds}`, confirm: raiseWords(limit) };
}
// "Server 1", "Server 1 and Server 2", "Server 1, Server 2 and Server 3".
export const listed = (names: string[]): string =>
  names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
