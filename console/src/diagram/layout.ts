// How a diagram lays boxes out: in columns, each to the right of everything it waits on. A task's checks use
// it for the jobs of a workflow (features/tasks/CheckFlow.tsx). A need that another need already waits on is
// not drawn: the line goes through that other need, so a job that names both an early job and the jobs after
// it does not also get a line back across the columns.

export interface FlowNode {
  id: string;
  // The ids that must finish before this one. An id that is not in the diagram is ignored.
  needs: readonly string[];
}

export interface Placed {
  columns: string[][];
  // from must finish before to. Both are ids in the diagram.
  edges: { from: string; to: string }[];
}

// The boxes in columns, and the lines between them. A cycle is drawn, once, and does not run the layout forever.
export function place(nodes: readonly FlowNode[]): Placed {
  const ids = new Set(nodes.map((n) => n.id));
  const needsOf = new Map(nodes.map((n) => [n.id, n.needs.filter((d) => ids.has(d) && d !== n.id)]));
  const ancestors = (id: string, path: Set<string>): Set<string> => {
    if (path.has(id)) return new Set();
    path.add(id);
    const out = new Set<string>();
    for (const need of needsOf.get(id) ?? []) {
      out.add(need);
      for (const earlier of ancestors(need, path)) out.add(earlier);
    }
    path.delete(id);
    return out;
  };
  const drawn = new Map<string, string[]>();
  for (const node of nodes) {
    const needs = needsOf.get(node.id) ?? [];
    const through = new Map(needs.map((need) => [need, ancestors(need, new Set([node.id]))]));
    // A need that some other need already waits on is reached through that other need.
    drawn.set(node.id, needs.filter((need) => !needs.some((other) => other !== need && through.get(other)?.has(need))));
  }
  const depth = new Map<string, number>();
  const visit = (id: string, path: Set<string>): number => {
    const known = depth.get(id);
    if (known !== undefined) return known;
    if (path.has(id)) return 0;
    path.add(id);
    const deps = drawn.get(id) ?? [];
    const here = deps.length ? 1 + Math.max(...deps.map((dep) => visit(dep, path))) : 0;
    path.delete(id);
    depth.set(id, here);
    return here;
  };
  nodes.forEach((node) => visit(node.id, new Set()));
  const columns: string[][] = [];
  for (const node of nodes) (columns[depth.get(node.id) ?? 0] ??= []).push(node.id);
  const edges: { from: string; to: string }[] = [];
  for (const [id, deps] of drawn) for (const dep of deps) edges.push({ from: dep, to: id });
  return { columns: columns.filter((column) => column.length > 0), edges };
}
