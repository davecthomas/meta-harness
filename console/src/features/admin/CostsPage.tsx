import { CostExplorer } from "../performance/PerformancePage";
import { PageHeader, usePageTitle } from "../../components/ui";
import { CostCompare } from "./CostCompare";

// Costs: what Muxxy costs in all, for the sysadmin. Every user's AI cost and the Google Cloud bill, together or
// apart, with the filters Performance has, and what the same work would cost on Claude's hosted harnesses. The
// links to the Google Cloud console are on the Google Cloud page.
export function CostsPage() {
  usePageTitle("Costs");
  return (
    <>
      <PageHeader title="Costs" />
      <CostExplorer between={(span, own) => !own && <CostCompare from={span.from} to={span.to} />} />
    </>
  );
}
