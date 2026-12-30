import type { ReactNode } from "react";
import { AsWritten } from "../../components/Said";
import { FindingCard } from "../../components/FindingCard";
import { fileUrl } from "../../codeHost";
import type { PlainLines } from "../../plainLines";

// The repo of a pull request on GitHub, from its address.
export function repoOf(prUrl: string | null | undefined): string | null {
  const m = /github\.com\/([^/]+\/[^/]+)\/pull\//.exec(prUrl ?? "");
  return m ? m[1] : null;
}

// One finding of a pull request's review: the shared card, with the reviewer's text as its evidence and a link to its
// line at the commit the review read. The Reviews tab, the operator's own review and the change's approval all draw
// it here; what each adds goes in the card's slots.
export function PullFinding({ finding, repo, commit, ...slots }: {
  finding: PlainLines & { path?: string | null; line?: number | null; body?: string };
  repo?: string | null;
  commit?: string | null;
  marks?: ReactNode;
  lead?: ReactNode;
  action?: ReactNode;
  over?: boolean;
  testId?: string;
}) {
  const { path, line } = finding;
  const href = path && repo && commit ? fileUrl(repo, commit, path, line) : null;
  return <FindingCard finding={finding} about="code" at={{ path, line, href }} {...slots}><AsWritten>{finding.body ?? ""}</AsWritten></FindingCard>;
}
