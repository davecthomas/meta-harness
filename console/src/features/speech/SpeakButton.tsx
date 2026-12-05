import { useEffect, useRef, useState, type ReactNode } from "react";
import { ActionIcon, Anchor, Popover, Stack, Text, Tooltip } from "@mantine/core";
import { IconMicrophone, IconMicrophoneOff, IconPlayerStopFilled } from "@tabler/icons-react";
import { call } from "../../client";

// A microphone beside a long text field: press it, speak, press it again, and what was said is added to the
// field. The words are worked out by a model with speech to text, paid for with the user's own key. With no
// such key the button is dimmed, and pressing it says which keys turn it on and links to where they are added.

export interface Speech {
  // Whether a press records: the user has a key for a provider with speech to text.
  enabled: boolean;
  // The providers with speech to text, and whether the user has each one's key.
  providers: { provider: string; name: string; set: boolean }[];
  // The longest recording taken, in seconds.
  max_seconds: number;
}

export const speechApi = {
  mine: () => call<Speech>("/v1/me/speech"),
  heard: (audio: Blob) =>
    call<{ text: string }>("/v1/me/speech", { method: "POST", body: audio, headers: { "Content-Type": audio.type || "audio/webm" } }),
};

// One read for every microphone on the page. Forgotten when it fails, so the next field asks again.
let asked: Promise<Speech> | null = null;
export function speech(): Promise<Speech> {
  asked ??= speechApi.mine().catch((err) => {
    asked = null;
    throw err;
  });
  return asked;
}
export function forgetSpeech(): void {
  asked = null;
}

function listed(names: string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} or ${names[names.length - 1]}`;
}

type State = "idle" | "recording" | "writing";

export function SpeakButton({ onText, label = "Speak" }: { onText: (text: string) => void; label?: string }) {
  const [mine, setMine] = useState<Speech | null>(null);
  const [state, setState] = useState<State>("idle");
  const [said, setSaid] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const recorder = useRef<MediaRecorder | null>(null);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => {
    let live = true;
    speech().then((found) => live && setMine(found), () => undefined);
    return () => {
      live = false;
      window.clearTimeout(timer.current);
      recorder.current?.stream.getTracks().forEach((track) => track.stop());
    };
  }, []);

  // Nothing to show until Muxxy has said whether speech is offered at all.
  if (!mine || !Array.isArray(mine.providers) || !mine.providers.length) return null;

  const start = async () => {
    setSaid(null);
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      setSaid("This browser cannot record. Use a current Chrome, Safari, Edge or Firefox.");
      setOpen(true);
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setSaid("The browser did not allow the microphone. Allow it for this site in the address bar, then press again.");
      setOpen(true);
      return;
    }
    const parts: Blob[] = [];
    const taking = new MediaRecorder(stream);
    taking.ondataavailable = (e) => e.data.size && parts.push(e.data);
    taking.onstop = async () => {
      window.clearTimeout(timer.current);
      stream.getTracks().forEach((track) => track.stop());
      recorder.current = null;
      const audio = new Blob(parts, { type: taking.mimeType || "audio/webm" });
      if (!audio.size) {
        setState("idle");
        return;
      }
      setState("writing");
      try {
        const { text } = await speechApi.heard(audio);
        if (text.trim()) onText(text.trim());
        else {
          setSaid("Nothing was heard. Press the microphone and speak again.");
          setOpen(true);
        }
      } catch (err) {
        setSaid(`${err instanceof Error ? err.message : "What you said could not be written"}. Press the microphone to try again.`);
        setOpen(true);
      } finally {
        setState("idle");
      }
    };
    recorder.current = taking;
    taking.start();
    setState("recording");
    timer.current = window.setTimeout(() => taking.state === "recording" && taking.stop(), mine.max_seconds * 1000);
  };

  const press = () => {
    if (state === "writing") return;
    if (state === "recording") {
      recorder.current?.stop();
      return;
    }
    if (!mine.enabled) {
      setSaid(null);
      setOpen((was) => !was);
      return;
    }
    setOpen(false);
    void start();
  };

  const names = listed(mine.providers.map((p) => p.name));
  const hint = !mine.enabled ? `${label}: needs a model key` : state === "recording" ? "Stop and write what you said" : state === "writing" ? "Writing what you said" : label;
  return (
    <Popover opened={open} onChange={setOpen} position="top-end" withArrow width={280} shadow="md">
      <Popover.Target>
        <Tooltip label={hint} disabled={open}>
          <ActionIcon
            variant={state === "recording" ? "filled" : "default"}
            color={state === "recording" ? "red" : undefined}
            size="md"
            aria-label={hint}
            aria-disabled={!mine.enabled}
            loading={state === "writing"}
            onClick={press}
            style={!mine.enabled ? { opacity: 0.5 } : undefined}
            data-testid="speak"
            data-state={mine.enabled ? state : "off"}
          >
            {state === "recording" ? <IconPlayerStopFilled size={16} /> : mine.enabled ? <IconMicrophone size={16} /> : <IconMicrophoneOff size={16} />}
          </ActionIcon>
        </Tooltip>
      </Popover.Target>
      <Popover.Dropdown>
        <Stack gap={6}>
          {said ? (
            <Text size="sm" role="alert" data-testid="speak-said">{said}</Text>
          ) : (
            <>
              <Text size="sm" data-testid="speak-needs-key">To speak instead of typing, add an API key for {names}.</Text>
              <Anchor href="/settings#model-keys" size="sm" data-testid="speak-add-key">Add a model key</Anchor>
            </>
          )}
        </Stack>
      </Popover.Dropdown>
    </Popover>
  );
}

// Props for a Textarea that takes speech: the microphone sits in the field's top right corner, and what was said
// goes after what is already there.
export function speaking(value: string, change: (next: string) => void): { rightSection: ReactNode; rightSectionProps: { style: { alignItems: "flex-start"; paddingTop: number } }; rightSectionWidth: number } {
  return {
    rightSection: <SpeakButton onText={(text) => change(value.trim() ? `${value.trimEnd()} ${text}` : text)} />,
    rightSectionProps: { style: { alignItems: "flex-start", paddingTop: 6 } },
    rightSectionWidth: 40,
  };
}
