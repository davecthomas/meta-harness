import { does, type Command } from "../../commands";
import { talk } from "./talk";

// The command the header's Talk button runs (TalkButton.tsx), so the palette lists it and its shortcut is on
// the list ? shows. The button, the shortcut and the palette press the one conversation.
export const talkCommand: Command = {
  id: "speech.talk",
  label: "Talk with Muxxy",
  says: "Starts a spoken conversation with Muxxy, or ends the one that is on.",
  takes: [],
  changes: false,
  keys: "mod+.",
  runs: does(() => talk.press()),
};

export const commands: Command[] = [talkCommand];
