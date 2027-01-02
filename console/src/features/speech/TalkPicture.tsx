// How faint the side that is not speaking is drawn, and the whole picture for a person who cannot talk.
const FAINT = 0.35;

// A person and a robot face to face, both speaking: the picture on the Talk button, and over the history of what was
// said with it. Each head is a group of its own, so that it can dim by itself. The paths' numbers are joined by
// commas, which a path reads as it reads spaces: the check of the console's wording
// (tests/outbound/test_fixed_strings.py) takes a long run of spaced numbers for a long sentence.
export function TalkPicture({ faint, height = 20 }: { faint: "person" | "robot" | "both" | null; height?: number }) {
  const shown = (side: "person" | "robot") => (faint === side || faint === "both" ? FAINT : 1);
  return (
    <svg width={(58 / 24) * height} height={height} viewBox="0 0 58 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <g opacity={shown("person")} data-testid="talk-person">
        <path d="M4.5,22v-4.2C3,16.4,2,14.3,2,12,2,7.6,5.4,4,9.6,4c3.3,0,5.4,2.2,5.4,5.2,0,.5-.1,1-.2,1.4l1.9,3H15v2.2c0,1.2-1,2.2-2.2,2.2H11V22" />
        <path d="M11.4,9.3v.01" />
        <path d="M19.6,12.4c1.1,1.3,1.1,3.1,0,4.4" />
        <path d="M22.6,10.4c2.1,2.5,2.1,5.9,0,8.4" />
      </g>
      <g opacity={shown("robot")} data-testid="talk-robot">
        <path d="M38.4,12.4c-1.1,1.3-1.1,3.1,0,4.4" />
        <path d="M35.4,10.4c-2.1,2.5-2.1,5.9,0,8.4" />
        <rect x="44" y="6" width="12" height="11" rx="2" />
        <path d="M44,12.6h-2.2v3.2H44" />
        <path d="M50,6V3.8" />
        <circle cx="50" cy="2.8" r=".9" fill="currentColor" />
        <path d="M47.4,10v.01" />
        <path d="M48,17v2.8h4.4V17" />
        <path d="M46,22h8.4" />
      </g>
    </svg>
  );
}
