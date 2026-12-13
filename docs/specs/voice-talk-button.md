# The header's Talk button turns on a conversation with Muxxy

Needs `docs/specs/voice-conversation.md` built first: the planner serves a spoken conversation at
`WS /v1/me/talk`, `POST /auth/talk-ticket` gives its ticket, and `GET /v1/me/talk` says whether the person can
talk.

## Why

A blind person using a screen reader can read Muxxy today, but only control by control. In a conversation they
hear what needs them and ask about it. The same helps anyone away from the keyboard or on a phone.

Today the console's microphones write speech into a field (`console/src/features/speech/SpeakButton.tsx`), and
the console plays no sound.

## What we want

- **A Talk button in the header**, beside Needs you, labeled "Talk with Muxxy": both sides speak, so every
  label, tooltip and message says "with". Its picture is drawn for it
  (`docs/specs/voice/talk.svg`): a person's head in profile facing right and a robot's facing left, face to
  face, with sound coming from both. A microphone stays the icon of the field microphones, which only write
  speech into a field. ⌘. or Ctrl+. presses the button. It dims for a person who cannot talk.
- **A tooltip names it**, on hover and on keyboard focus: "Talk with Muxxy", with the shortcut. While a
  conversation is on it says "End the conversation". For a person who cannot talk it says which key turns the
  button on, as the field microphones do.
- **One press turns the conversation on, and it stays on.** Nobody holds the button. The console gets a ticket,
  opens the socket, sends the microphone's sound and plays Muxxy's voice as it arrives. It sends sound the whole
  time, silence included, since the gateway times the reply by it. Muxxy speaks first.
- **The button shows whose turn it is.** While the conversation is on, the robot dims while the person speaks
  and the person dims while Muxxy speaks. The panel under the button says "Listening" or "Muxxy is speaking".
- **Either can interrupt.** When the person talks over Muxxy (the `interrupted` frame), the console stops
  playing at once.
- **The words show under the button**: what the person said and what Muxxy said (`transcript` frames),
  newest last. They go to no live region, so a screen reader does not read aloud what Muxxy just said.
- **What to say shows under the words**: the planner's suggestions (`suggest` frames) as up to four buttons
  under "You can say". A press sends the button's words as typed text (the `text` frame), and Muxxy answers
  aloud as if the person had said them. The buttons change with each `suggest` frame.
- **The open page.** At the start and at each change of page, the console sends the page's title and the goal
  or task it shows.
- **It ends** on a second press, when the person signs out or closes the page, and when the gateway ends it.
  The line under the button then says why it ended and what it cost (`console/src/money.ts`).
- **A failure** shows beside the button with what to do next: the browser refused the microphone, or the
  socket could not open after its retries.

Paths: console/src/features/speech, console/src/App.tsx

## How it looks

The button at rest, with its tooltip, and while Muxxy speaks:

![The Talk button at rest, with its tooltip, and while Muxxy speaks, in light and dark](voice/talk-button.png)

The panel after one command, with the words, what Muxxy understood (`docs/specs/voice-understood.md`) and what
to say next:

![The panel under the Talk button after a command, light](voice/talk-panel-light.png)

![The panel under the Talk button after a command, dark](voice/talk-panel-dark.png)

## Tests

A fake socket stands in for the edge.

- A press opens the socket with a ticket in its first frame, and a second press ends it.
- An `interrupted` frame stops the sound that is playing.
- The words of both sides show under the button, and no live region holds them.
- The suggestions show as buttons under "You can say", and a press sends its words as a `text` frame.
- A change of page sends the new page's title and what it shows.
- The button's label and its tooltip say "Talk with Muxxy".
- A person who cannot talk gets a dimmed button whose tooltip names the key to set.
- The tooltip shows on hover and on keyboard focus, and says "End the conversation" while one is on.
