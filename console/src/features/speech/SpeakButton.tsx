import { useEffect, useRef, useState, type ReactNode } from "react";
import { ActionIcon, Anchor, Popover, Stack, Text, Tooltip } from "@mantine/core";
import { IconMicrophone, IconMicrophoneOff, IconPlayerStopFilled } from "@tabler/icons-react";
import { api } from "../../api";
import { useAction } from "../../action";
import { useData } from "../../data";
import { openText } from "../../components/ReadFailed";

// A microphone beside a long text field: press it, speak, press it again, and what was said is added to the
// field. The words are worked out by a model with speech to text, paid for with the user's own key. With no
// such key the button is dimmed, and pressing it says which keys turn it on and links to where they are added.
// Every microphone on the page shows one read of whether speech is offered, and a key set in any tab turns them
// on (speech/api.ts).

function listed(names: string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} or ${names[names.length - 1]}`;
}

export function SpeakButton({ onText, label = "Speak" }: { onText: (text: string) => void; label?: string }) {
  const mine = useData(api.speech()).data;
  const [recording, setRecording] = useState(false);
  const [said, setSaid] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  // The recording, sent to be written as text: busy from the stop until the text is in the field.
  const sending = useAction();
  const recorder = useRef<MediaRecorder | null>(null);
  const timer = useRef<number | undefined>(undefined);

  // A field that goes away while recording lets go of the microphone.
  useEffect(
    () => () => {
      window.clearTimeout(timer.current);
      recorder.current?.stream.getTracks().forEach((track) => track.stop());
    },
    [],
  );

  // Nothing to show until Muxxy has said whether speech is offered at all.
  if (!mine || !Array.isArray(mine.providers) || !mine.providers.length) return null;

  const state = sending.busy ? "writing" : recording ? "recording" : "idle";
  const start = async () => {
    setSaid(null);
    sending.clear();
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
      setRecording(false);
      const audio = new Blob(parts, { type: taking.mimeType || "audio/webm" });
      if (!audio.size) return;
      const heard = await sending.act(async (run) => {
        const { text } = await run(api.speechHeard(audio));
        if (text.trim()) onText(text.trim());
        else {
          setSaid("Muxxy heard nothing. Press the microphone and speak again.");
          setOpen(true);
        }
      });
      if (!heard) setOpen(true);
    };
    recorder.current = taking;
    taking.start();
    setRecording(true);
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
      sending.clear();
      setOpen((was) => !was);
      return;
    }
    setOpen(false);
    void start();
  };

  const names = listed(mine.providers.map((p) => p.name));
  // Why the recording was not written: the service's reason, then what to do.
  const failed = sending.failed ? `${openText(sending.failed.said)}. Press the microphone to try again.` : null;
  const told = failed ?? said;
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
          {told ? (
            <Text size="sm" role="alert" data-testid="speak-said">{told}</Text>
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
