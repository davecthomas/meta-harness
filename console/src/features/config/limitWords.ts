import { moneyWhole, number } from "../../display";
import type { PickedNameProps } from "../../components/PickedName";
import type { VmSizeCost } from "../admin/api";

// A size of server as a limit: "28, $1,529 per month".
const limitSaid = (size: VmSizeCost): string => `${number(size.slots)}, ${moneyWhole(size.usd_per_month)} per month`;

// How a limit of auto-scaling reads, on Scale and cost and on the Advanced tab. It saves a machine type, and shows how
// many task sandboxes that size runs and what it costs. The list to pick from names the machine type too, as the
// Google Cloud bill does: "28, $1,529 per month (n2-highmem-32)". An empty one reads as `empty` and the size that
// stands for it, when that is known. A saved size that is not among the sizes keeps its machine type.
export function limitWords(saved: unknown, sizes: VmSizeCost[], empty: string, automatic?: VmSizeCost | null): Pick<PickedNameProps, "shown" | "said" | "empty"> {
  const of = (name: unknown) => sizes.find((size) => size.machine_type === name);
  const size = of(saved);
  return {
    shown: size && limitSaid(size),
    said: (name) => {
      const named = of(name);
      return named ? `${limitSaid(named)} (${name})` : name;
    },
    empty: automatic ? `${empty} (${limitSaid(automatic)})` : empty,
  };
}
