import { sending, sends, taken, type Command } from "../../commands";
import { raiseAsks, type Raise } from "./serverWords";

// What a sysadmin does with the servers that hold only task sandboxes, each as a command (see goals/goalCommands.ts).
// The service holds every one of them to the limit on what added servers cost (costs/by_hand.py). The Scale and cost
// page and the needs list run these.

const area = "scale";

export const SCALE = {
  add_server: {
    ...sending("scale.add_server", "Add a server", "Adds servers that hold only task sandboxes and turns Auto-scaling off.", ["count"], sends("scaleServers", (given) => [{ add: taken(given, "count") }])),
    area,
  },
  remove_server: {
    ...sending("scale.remove_server", { label: "Remove the server", short: "Remove" }, "Removes a server once its tasks finish and turns Auto-scaling off.", ["server"], sends("scaleServers", (given) => [{ remove: taken(given, "server") }])),
    area,
  },
  keep_server: {
    ...sending("scale.keep_server", { label: "Keep the server", short: "Keep it" }, "Keeps a server Muxxy is removing and turns Auto-scaling off.", ["server"], sends("scaleServers", (given) => [{ keep: taken(given, "server") }])),
    area,
  },
  set_limit: {
    ...sending("scale.set_limit", "Set the limit on added servers", "Sets the most to spend on added servers per month.", ["amount"], sends("scaleServers", (given) => [{ limit: taken(given, "amount") }])),
    area,
  },
  // The button's, on a page that may be older than another sysadmin's higher limit: the service never lowers one for it.
  raise_limit: {
    ...sending("scale.raise_limit", "Raise the limit on added servers", "Raises the most to spend on added servers per month.", ["amount"], sends("scaleServers", (given) => [{ raise_to: taken(given, "amount") }])),
    area,
  },
  // These two start the deploy for what is asked for already. Each takes a server the change is about, so it is offered
  // only beside that change.
  start_now: {
    ...sending("scale.start_now", { label: "Start the deploy for the servers", short: "Start it now" }, "Starts the deploy that adds or removes the server now.", ["server"], sends("scaleServers", () => [{ now: true }])),
    area,
  },
  try_again: {
    ...sending("scale.try_again", { label: "Try the change of servers again", short: "Try again" }, "Asks again for the change of servers Muxxy could not make.", ["server"], sends("scaleServers", () => [{ now: true }])),
    area,
  },
};

// The command that raises the limit, here or as a need's, with its question for one raise.
export const askedToRaise = <C extends Command>(command: C, raise: Raise): C => ({ ...command, asks: raiseAsks(raise) });
