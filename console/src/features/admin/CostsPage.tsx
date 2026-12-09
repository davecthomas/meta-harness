import { CostExplorer } from "../performance/PerformancePage";
import { PageHeader, usePageTitle } from "../../components/ui";
import { HarnessCompare } from "./HarnessCompare";

// Costs: what Muxxy costs in all, for the sysadmin. Every user's AI cost and the Google Cloud bill, together or
// apart, with the filters Performance has, and what the same work would have cost on other coding harnesses. The
// page opens on AI, and the comparison follows the pick: Muxxy's AI against the others, or under All with the
// cloud bill added. Under Cloud it is hidden, since the others' costs are AI costs. The comparison is at the bottom
// of the page, folded until a person opens it. A registered user picked beside the category narrows every figure to
// that user's AI costs. The links to the Google Cloud console are on the Google Cloud page.
export function CostsPage() {
  usePageTitle("Costs");
  return (
    <>
      <PageHeader title="Costs" />
      <CostExplorer
        byUser
        after={(span, own, category) =>
          !own && category !== "cloud" && <HarnessCompare from={span.from} to={span.to} withCloud={category === "all"} />
        }
      />
    </>
  );
}
