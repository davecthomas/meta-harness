import type { Feature } from "../types";
import { commands } from "./commands";

// Speech has no page of its own: a microphone beside a field (SpeakButton.tsx) and the header's Talk button
// (TalkButton.tsx), whose command is registered here.
export const feature: Feature = { routes: [], nav: [], commands };
