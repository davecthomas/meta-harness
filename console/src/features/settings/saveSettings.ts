import { useRef } from "react";
import { api, type UserSettings } from "../../api";
import { NotSent, type Run } from "../../action";
import { fresh, useData } from "../../data";
import { setVoice } from "../../said";

// Saves one change to the signed-in user's own settings, wherever a page shows one of them: Settings itself, and the
// page where a person connects an AI app.
export function useSaveSettings(): (change: (s: UserSettings) => UserSettings, run: Run) => Promise<void> {
  // The sysadmin's defaults, whose voice Muxxy speaks in where the user has set none of their own.
  const defaults = useData(api.settingDefaults()).data;
  // Saves run one at a time, each after the one before it has stored, so a second commit made while the
  // first is in flight builds on the first's result instead of the settings both started from.
  const queue = useRef<Promise<unknown>>(Promise.resolve());

  // Saves one field, its send through the field's `run`. A failure stays beside the field with the reason.
  function save(change: (s: UserSettings) => UserSettings, run: Run): Promise<void> {
    const go = async (): Promise<void> => {
      // From the settings as they are now, not as this page loaded them: a page left open saved its old copy
      // over a choice made since, and a user's YOLO went back to Standard (2026-11-29).
      let now: UserSettings;
      try {
        now = await fresh(api.settings());
      } catch {
        throw new NotSent("Muxxy could not read your settings, so it saved nothing. Try again.", "");
      }
      const stored = await run(api.saveSettings(change(now)));
      // What Muxxy says on every page follows the voice just saved, without a reload.
      setVoice({ tone: stored.overrides?.voice?.tone ?? defaults?.voice?.tone, detail: stored.overrides?.voice?.detail ?? defaults?.voice?.detail });
    };
    const next = queue.current.then(go, go);
    queue.current = next;
    return next;
  }
  return save;
}
