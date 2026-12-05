# Pipi

Pipi is a study buddy that lives on your laptop screen. When it's time for a break, it jumps
off the screen and into the little robot on your desk, plays a game with you, and then jumps
back so you can keep reading.

We built it for the Human–Agent Interaction course at Leiden University to study a simple
question: if the same character moves from a screen into a robot, do people still see it as
the same character?

<p align="center">
  <img src="media/migration.gif" width="806" alt="Pipi waves on the laptop screen, jumps off the right edge, and a moment later the robot on the desk wakes up, says 'Hop! Hi again!', waves and acts out a bird.">
</p>
<p align="center"><sub>Left: the desktop pet. Right: our simulated Alpha Mini, which we use
when the real robot isn't around. The robot wakes up 0.8 s after Pipi leaves the screen.</sub></p>

<!--
  LAB PHOTO / VIDEO GOES HERE.
  1-2 shots of the real Alpha Mini next to the laptop, ideally the jump filmed with a phone.
  Save as media/lab-desk.jpg (and media/lab-jump.gif or a link to the video), then:
  <p align="center"><img src="media/lab-desk.jpg" width="806" alt="..."></p>
  No participants in frame, no faces, nothing from a real session.
-->

## A session, start to finish

A participant sits at the laptop with the robot standing next to it. The session itself
takes about ten to fifteen minutes.

1. **Meeting Pipi.** Pipi pops up in the corner of the screen and asks which personality it
   should have today: cheerful, calm or witty. Then it asks for your name, what you do for
   fun, and how you feel about reading.
2. **Reading.** You get four minutes with a short popular-science article. Pipi stays quiet on
   the screen, yawns a little near the end, and helps if you ask what a word means.
3. **The jump.** Break time. Pipi waves, jumps off the edge of the screen, and the robot
   wakes up: "Hop! Hi again!"
4. **Break on the robot.** It chats with you about what you told it earlier, then plays
   *Crocodile*: the robot acts out a word and you guess. After that you pick a second game:
   a staring contest (the webcam counts your blinks) or *Reverse Crocodile*, where you act
   and the robot guesses.
5. **Back to the screen.** The robot says goodbye, Pipi lands back on the laptop, and the
   session ends.

The experimenter follows along on a second device and can step in at any point (more on that
below). After the session we interview the participant.

## What makes it "the same Pipi"

The interesting part of the study is the jump, so we gave Pipi a fixed set of things that
carry over from one body to the other:

- the name, and the personality you picked at the start,
- a catchphrase on landing ("Hop!") and a signature wave,
- memory: the robot brings up what you told the pet ten minutes earlier.

The simulated robot also gets Pipi's voice and cyan eyes. The real Alpha Mini can't do
either: it only speaks with its own built-in voice (playing our audio on it failed in the
lab) and its eyes don't change colour. So on the real robot, Pipi has to be recognisable
from what it says and does, not from how it looks or sounds. That's one of the things we ask
participants about afterwards.

Each cue can be switched off in `config/`, and every session log records which ones were on.
That lets us ask participants about specific cues instead of a general "did it feel like the
same agent?".

## How it's built

One program, the **brain**, does all the thinking. The bodies only show what it tells them.

```
  microphone, webcam
          │
          ▼
  brain (Python) ── speech-to-text, dialogue, text-to-speech, session flow, memory, study log
     │                  │                     │
     │ WebSocket        │ WebSocket           │ RidK API
     ▼                  ▼                     ▼
  desktop pet        simulated robot       Alpha Mini
  (Electron,         (browser, three.js)   (the real robot)
   three.js)
          ▲
          │ WebSocket
  Wizard-of-Oz panel (browser on a second laptop or phone)
```

Moving Pipi to the robot means telling one body to leave and the other to arrive. The brain
doesn't care which body is which, so the simulated robot and the real Alpha Mini can be swapped
mid-session.

Because this runs in front of participants and examiners, most of the work went into making
it hard to break:

- Every call to the network or the robot has a timeout and a fallback line. If the language
  model is slow, Pipi says a scripted line instead of going silent.
- If the robot doesn't wake up within three seconds, Pipi simply stays on the screen and the
  break happens there.
- You can talk over Pipi to interrupt it, the same as with a person.
- `pipi offline` runs a full session with no API key at all, using the computer's own voice.
- About 1,000 Python tests plus the TypeScript suites run on Windows and macOS in CI. Every
  piece of hardware (microphone, camera, robot, speaker) has a fake version for the tests.

The language model is `gpt-5-nano`, with `gpt-4o-mini-transcribe` for speech-to-text and
`gpt-4o-mini-tts` for the voice. Those are the models the course allows, and the names
live in `config/base.yaml`, not in the code.

## The experimenter's panel

<p align="center">
  <img src="media/woz-panel.png" width="806" alt="The Wizard-of-Oz panel during a simulated session: the phase GAME CROCODILE in large letters, a transcript with per-turn timings, both bodies marked OK, and a list of sent commands.">
</p>
<p align="center"><sub>The panel during a simulated session (<code>pipi_brain.tools.woz_demo</code>,
so the transcript is made up).</sub></p>

In a real session the system runs on its own, but the experimenter always has a way in. The
panel shows the current phase, what was said and how long each reply took (anything over
2.5 s is highlighted), and whether each body is connected. From the panel you can skip or
repeat a phase, make Pipi say something, start a game, or stop everything. Every button press
asks for a reason and goes into the log, so afterwards we know which parts of a session were
"wizarded".

## Pipi itself

<p align="center">
  <img src="media/pipi.png" width="200" alt="Pipi: a small white robot with a rounded screen for a face, cyan eyes, a sprout antenna and a teal belly.">
</p>

Pipi was modelled, rigged and animated in Blender entirely from Python scripts
(`assets/pipi3d/`), so any change to the model can be rebuilt with one command. It has 23
animation clips, and the eyes and mouth are swappable images. The simulated Alpha Mini is
built the same way (`assets/alpha_mini/`) and shares Pipi's skeleton names, so most clips
work on both.

<p align="center">
  <img src="media/pipi-clips.png" width="806" alt="A grid of 23 Pipi poses, one per animation clip: idle, talk, think, happy, signature wave, jump out, jump in, sleep, listen, nod, shake head, poke, giggle, spin, dance, shy, surprised, yawn, look around, dangle, land, celebrate and love.">
</p>

## Running it

You need Python 3.11 or 3.12, Node.js 22 or newer, and a microphone. A webcam is optional
(it's used for the staring contest and Reverse Crocodile).

```bash
git clone https://github.com/YarikMaydebura/Pipi.git pipi
cd pipi
npm install
npm run build

cd brain
python3.11 -m venv .venv            # Windows: py -3.11 -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\Activate.ps1
pip install -e ".[dev,vision]"
```

Then, from `brain/`:

```bash
pipi offline --persona cheerful     # full session, no API key needed
pipi showcase                       # every animation in a loop, nothing else
pipi session                        # the real thing; needs OPENAI_API_KEY in ../.env
pipi session --config ../config/study.yaml --participant P01   # a study session
```

`pipi session` opens the desktop pet, the simulated robot and the experimenter panel. To use
the real Alpha Mini, add the RidK details to `.env` (see `.env.example`) and pass
`--robot real`.

Tests: `pytest` in `brain/`, and `npm run check` in the repository root.

## What's where

| Folder | What's in it |
|---|---|
| `brain/` | The brain: session flow, speech, dialogue, games, memory, logging, robot control |
| `desktop-pet/` | Pipi on the screen (Electron + three.js) |
| `web/` | The Wizard-of-Oz panel and the simulated robot |
| `shared/` | The message format the brain and the bodies use to talk to each other |
| `config/` | Everything tunable: timers, personas, game words, robot motions, the three modes |
| `assets/` | Blender scripts for Pipi and the simulated robot |

There are three modes: `dev` (simulated robot, short timers), `study` (real robot, the fixed
flow every participant gets) and `demo` (every game, played in a loop).

## About the data

Session logs contain what participants said, so they stay on the experimenter's laptop and
never go into this repository. Audio isn't saved, and camera frames are only used live (for
counting blinks and guessing poses), never stored.

## Team

Group 29, Human–Agent Interaction, Leiden University, 2026:
Yaroslav Maydebura, Jiyuan Shen, Jan Gesterkamp and Simão Marques.
