// The plain lines a review's finding opens with, as the services serve them (outbound/findings.py): what the work is
// for, the problem, and the fix or the choice. plain_ok: whether they passed the check for plain words. A finding
// from before findings had them holds none.
export interface PlainLines {
  purpose?: string;
  problem?: string;
  fix?: string;
  plain_ok?: boolean;
}

// A finding in one line: its problem in plain words, else its evidence as the reviewer wrote it.
export function briefly(finding: PlainLines, evidence: string): string {
  return finding.plain_ok && finding.problem ? finding.problem : evidence;
}
