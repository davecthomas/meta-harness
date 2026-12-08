import { CostExplorer } from "../performance/PerformancePage";
import { PageHeader, usePageTitle } from "../../components/ui";
import { HarnessCompare } from "./HarnessCompare";

// Costs: what Muxxy costs in all, for the sysadmin. Every user's AI cost and the Google Cloud bill, together or
// apart, with the filters Performance has, and what the same work would have cost on other coding harnesses. The
// links to the Google Cloud console are on the Google Cloud page.
export function CostsPage() {
  usePageTitle("Costs");
  return (
    <>
      <PageHeader title="Costs" />
      <CostExplorer between={(span, own) => !own && <HarnessCompare from={span.from} to={span.to} />} />
    </>
  );
}
