import { accessOf } from "../../access";
import { api } from "../../api";
import { changed, shown } from "../../data";
import { speechApi, type Talk } from "./api";
import { converse, type Barred } from "./conversation";
import { browserSound } from "./sound";

// The console's one conversation with Muxxy, on a real socket and the browser's sound. The header's Talk button
// shows it (TalkButton.tsx), and the button, the shortcut and the command palette all press it (commands.ts).

// Where a sysadmin chooses the model for the job, and where anyone adds a key of their own.
const MODELS = { label: "Choose a model", to: "/config?kind=ai_models" };
const KEYS = { label: "Add a model key", to: "/settings#model-keys" };

// What keeps this person from talking, or null when nothing does. Before Muxxy has said whether they can, nothing
// is held against them: a press is answered by the planner, which says why it opened no conversation. choosesModels:
// whether they change the AI models configuration, where the model is chosen.
export function whyNot(talk: Talk | null, choosesModels: boolean): Barred | null {
  if (!talk || talk.enabled) return null;
  if (!talk.chosen) {
    return choosesModels
      ? { tip: "Talk with Muxxy: choose a model for it", said: "Talking with Muxxy needs a model. Choose one for the job Talk with Muxxy.", fix: MODELS }
      : { tip: "Talk with Muxxy: an admin has to choose a model for it", said: "Talking with Muxxy needs a model. Ask an admin to choose one for the job Talk with Muxxy.", fix: null };
  }
  const key = talk.providers[0]?.name ?? "the model's provider";
  return { tip: `Talk with Muxxy: add an API key for ${key}`, said: `To talk with Muxxy, add an API key for ${key}.`, fix: KEYS };
}

export const talk = converse({
  // What the store last read: the Talk button keeps both reads on show, so they are current at a press.
  barred: () => whyNot(shown(speechApi.talk()), accessOf(shown(api.me())).changes("ai_models")),
  ticket: () => api.ticket("talk"),
  socket: (address, hears) => {
    const socket = new WebSocket(address);
    // Sound arrives as bytes to play, not as a file to read.
    socket.binaryType = "arraybuffer";
    socket.onopen = hears.open;
    socket.onmessage = (event) => hears.frame(event.data);
    // A socket that fails closes too, so one handler hears both.
    socket.onclose = hears.closed;
    return socket;
  },
  sound: browserSound,
  changed: (what) => void changed(what),
});
