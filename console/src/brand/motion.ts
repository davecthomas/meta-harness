// Whether the system asks for less motion. Every moving part of the brand reads it here: the splash, the ink and a
// celebration.
export function reducedMotion(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}
