import { sending, sends, taken, type Given } from "../../commands";

// What a sysadmin does with a move of the VM that Muxxy makes by itself, each as a command (see goals/goalCommands.ts).
// Each takes the machine type the button names, so a press never moves the VM to a size picked since
// (costs/autoscale.py). The Scale and cost page and the needs list run these.

const size = (given: Given) => taken(given, "machine_type");

export const SCALE = {
  move_now: {
    ...sending("scale.move_now", { label: "Resize the server now", short: "Move now" }, "Moves Muxxy to the size of server it picked, once running tasks finish.", ["machine_type"], sends("scaleMoveNow", (given) => [size(given)])),
    area: "scale",
  },
  try_again: {
    ...sending("scale.try_again", { label: "Try the server resize again", short: "Try again" }, "Asks again for the size of server Muxxy could not move to.", ["machine_type"], sends("scaleTryAgain", (given) => [size(given)])),
    area: "scale",
  },
};
