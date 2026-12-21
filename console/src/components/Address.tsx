// An email that breaks after its "@" where its column is narrow, so it is never cut inside a name and the columns
// beside it keep their room.
export function Address({ of }: { of: string }) {
  const at = of.indexOf("@") + 1;
  return <>{of.slice(0, at)}<wbr />{of.slice(at)}</>;
}
