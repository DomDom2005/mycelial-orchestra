# Mycelial Orchestra

**English** · [Polski](README.pl.md)

Software for an experiment in which a person plays the guitar or the piano to
living oyster mushroom mycelium, its voltage signal is turned into music in the
same key, and an AI learns how this particular sample responds and picks the next
phrases. Killed mycelium and
bare substrate are measured next to the living samples, so that a response from
the fungus can be told apart from a response of the electronics.

**Everything runs without hardware.** A mycelium simulator takes you through the
whole experiment, the analysis, the statistics and the music on a laptop:

```bash
pip install -e ".[dev]"
myco selftest                 # checks the whole chain in a few seconds
myco panel --simulate         # live panel in the browser, one turn in 20 s
myco demo --out out/demo      # 2 days of 12 turns: report + MIDI + WAV
```

![Live panel: glowing mycelium, voltage charts and a phrase just recorded on a guitar](docs/images/panel.jpg)

The program's messages, the reports and the files in `docs/` are in Polish.

## Contents

- [What it does](#what-it-does)
- [Quick start](#quick-start)
- [Commands](#commands)
- [Live panel](#live-panel)
- [Playing an instrument](#playing-an-instrument)
- [Experiment guard](#experiment-guard)
- [Fungal ear](#fungal-ear)
- [What the mycelium liked](#what-the-mycelium-liked)
- [What one turn looks like](#what-one-turn-looks-like)
- [How the response is measured](#how-the-response-is-measured)
- [How the AI works](#how-the-ai-works)
- [What the report shows](#what-the-report-shows)
- [Hardware and firmware](#hardware-and-firmware)
- [Electrical safety](#electrical-safety)
- [Biological safety](#biological-safety)
- [Assumptions and what this code does not know](#assumptions-and-what-this-code-does-not-know)
- [Repository layout](#repository-layout)
- [Development](#development)

## What it does

| Part | Module | Description |
|------|--------|-------------|
| Acquisition | `devices/` | ESP32 + 4× ADS1115 over USB or Wi-Fi, or the simulator |
| Recording | `recording.py` | session folder: signal in CSV, turns and events in JSONL, metadata in JSON |
| Analysis | `analysis.py` | drift removal, spike detection, response per turn |
| Statistics | `stats.py` | permutation tests, Cliff's delta, bootstrap, BH correction |
| Memory test | `drift.py` | compares the first day with the last |
| Instruments | `instruments.py`, `transcribe.py`, `phrase.py` | guitar from a microphone, piano over MIDI, notes → pulses, key and tempo |
| Live playing | `live.py` | the answer during turns: speaker, MIDI and recording |
| Live panel | `panel.py`, `web/` | charts, glowing mycelium and playing in the browser, also on a phone |
| Album | `album.py` | past sessions: list, listening and MP3 |
| Concert mode | `concert.py`, `web/mycelium.js`, `web/concert.js` | full screen for an audience: a colony grown from every phrase of every session |
| App | `app.py` | the same panel in its own window, without a browser or a terminal |
| Guard | `guard.py`, `notify.py` | detects faults during a recording and notifies your phone |
| Fungal ear | `ear.py` | guesses the rhythm from the response alone, living mycelium against controls |
| Orchestra | `orchestra.py` | an instrument and a volume for every box |
| What it liked | `preferences.py` | which phrases the sample responds to most, day by day, against controls |
| Sonification | `sonify.py` | signal → MIDI and WAV, no external synthesizer |
| AI | `ai/` | Bayesian regression on rhythm features, Thompson or UCB |
| Experiment | `experiment.py` | turn loop, safety, learning on the fly |
| Report | `report.py` | four success criteria computed from the data |
| Command line | `cli.py` | `myco` |

## Quick start

```bash
git clone https://github.com/DomDom2005/mycelial-orchestra
cd mycelial-orchestra
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

Without hardware:

```bash
myco demo --out out/demo --turns 24 --days 2    # full run, about 25 s
cat out/demo/raport.md                          # report with the criteria
```

With hardware (after flashing the firmware, see [docs/hardware.md](docs/hardware.md)):

```bash
myco doctor --port COM3                              # does the board respond
myco notify                                          # once: alerts on your phone
myco listen --port COM3 --hours 48 --out data/nasluch   # stage 2: listening only
myco panel --port COM3 --out data/live               # play in the browser
myco run --port COM3 --turns 36 --days 3 --out data/sesja   # stages 4-6
myco report data/sesja --print
myco sonify data/sesja --out out/koncert
```

On Windows the port looks like `COM3`, on Linux like `/dev/ttyUSB0`. Over Wi-Fi,
use `--host 192.168.1.42` instead of `--port`.

## Commands

| Command | Purpose |
|---------|---------|
| `myco selftest` | checks the whole chain without hardware (CI runs the same) |
| `myco demo` | the whole experiment on the simulator: data, report, MIDI, WAV |
| `myco doctor` | whether the board responds, its noise and resolution |
| `myco listen` | stage 2: recording without stimuli for a given number of hours |
| `myco app` | play live in its own window: piano, guitar or a recording |
| `myco panel` | play live in the browser: piano, guitar or a recording |
| `myco play` | play live in the terminal, with a microphone, a MIDI piano or a key |
| `myco phrase` | what the program hears in a recording; saves phrases for the AI |
| `myco run` | stages 4–6: turns with a rhythm, AI alternating with random choice |
| `myco ear` | fungal ear: can the rhythm be guessed from the response |
| `myco notify` | sets up guard notifications on your phone |
| `myco analyze` | analysis of a saved session, group comparison, memory test |
| `myco report` | report with the four success criteria |
| `myco sonify` | MIDI and WAV from a session |
| `myco plan` | preview of the next turns without measuring |
| `myco power` | how many turns are needed to detect an effect of a given size |
| `myco sessions` | list of sessions in a folder |

`--json` goes before the command (`myco --json report …`) and prints output for
further processing. Commands that measure accept `--config file.toml` and
`--simulate`. Useful when trying things out: `--turn-scale 0.05` makes all phases
of a turn twenty times shorter while keeping their proportions.

Without `--out` a recording goes to `data/<command>-<date>`. A folder that
already holds a session is never overwritten; add `--resume` to continue it.

## Live panel

```bash
myco panel --simulate            # no hardware, time runs 60 times faster
myco panel --host 192.168.1.42   # with real mycelium
```

The browser opens a page with a voltage chart for every box and a drawing of the
mycelium. A box glows with its current voltage, and a flash runs along the
threads when a voltage spike starts. The threshold in millivolts is the same for
all boxes, so killed mycelium does not flash just because it is quieter.

Play a phrase on a guitar or a piano (see
[Playing an instrument](#playing-an-instrument)), check what the program heard
and send it. It plays in the next turn; several people can queue up. When nobody
plays, the program picks, unless you untick that box. Without an instrument you
can tap a rhythm under "Wystukaj sam rytm". "Włącz dźwięk" turns on sound in the
browser, so you can also hear it on a phone.

**On a phone:** click "Otwórz na telefonie" and scan the QR code. The phone has
to be on the same Wi-Fi. If Windows asks about the firewall, allow private
networks. The address contains a random key, new for every run, because anyone
who has it can send pulses to the mycelium. `--local` keeps the panel on this
computer only.

`myco run`, `myco listen` and `myco ear` show the same page when you add
`--panel`. There it only displays, because the program decides what to play.

<img src="docs/images/panel-phone.jpg" alt="The panel on a phone" width="300">

### Album of past sessions

Click "Album" to see every session in the `data/` folder, newest first. "Posłuchaj"
plays one, "Zapisz MP3" saves it to a file. The album only reads: it never changes
or adds anything in a session's folder. It also shows sessions that were cut short
(you hear what was recorded) and says which ones are damaged. The session that is
being recorded becomes available when it ends; in the app window you can listen to
it straight away, without restarting.

You hear what the panel played: each box on its instrument, with the volumes saved
in that session. Older sessions have no saved orchestra, so the living mycelium plays
on the default instruments. Time runs 30 times faster. During the pulses
and for a minute after them you hear the rhythm itself, because the voltage is then
a trace of the electronics. Gaps in the recording are cut out. A session that would
last over 10 minutes is sped up more, so two days of listening also fit in 10 minutes.
Preparing such a long one takes about ten seconds.

### Orchestra

Every box plays its own instrument, in its own register and in one shared key:
bass, strings, bells and a flute for the living samples, then harp, organ, marimba
and clarinet. In the "Orkiestra" section you pick another instrument for a box and
set its volume; ▶ plays a short sample of it. The dot next to a name lights up when
that box sounds. This changes only what you hear, never the measurement or the AI.

The control boxes start muted, so by default you hear the living mycelium alone.
Turn them up to compare. **Do not judge by ear who is alive:** pitch and loudness
follow each box's own fluctuations, so quiet electrical noise from a control
becomes notes too.

The settings are shared by every open page and kept for the next session (in
`.mycelial-orchestra/orkiestra.json` in your home folder). The session folder gets
its own `orkiestra.json`, so `myco sonify` plays the recording with the last
settings of that session. A session nobody listened to has no such file: then all
boxes play equally loud. `--channels killed1` makes a box audible even if it was
muted.

### Concert film

"Zrób film" in the "Film z koncertu" section makes a vertical MP4 (H.264 and AAC,
the formats every phone plays) with the glowing mycelium and its music. The button
works once the mycelium has answered the first rhythm. The film lasts up to about
75 seconds: the program picks the strongest answers, and turns played by a human
come first. The result plays right in the panel; "Zapisz film" saves a copy, also on
a phone that has the panel open, and "Pokaż plik w folderze" opens the session folder.

<img src="docs/images/film.jpg" alt="A frame of the concert film" width="240">

Picture and sound come from the same list of notes, so a box flashes at the moment
its note starts. The music is the orchestra you set for that session. A film from the
simulator says "symulowana grzybnia" under the title. The answer is sped up 30 times,
which is written at the bottom of the picture.

`myco film data/session-name` makes a film from any earlier session.

### Concert mode

"Tryb koncertowy" fills the whole screen of a TV or a projector with one digital
mycelium. Every phrase you play grows a new branch: each stroke becomes a side
thread, longer when you played louder. When concert mode opens, the colony grows
back from every session in `data/`, oldest first, with the dates on the screen.

<img src="docs/images/concert.jpg" alt="Concert mode: a colony grown from the phrases of several sessions" width="720">

**The shape is a memory of your playing, not a measurement.** Only the light is live:
the glow and the waves come from the voltage of the living boxes, and a branch
flashes with each of their notes you can hear. Rhythms chosen by the program grow
nothing. A phrase stays for good once its turn is finished. Sessions are only read,
never changed; damaged ones are skipped.

- **Two screens** (Windows display mode "Extend"): in `myco app` the concert opens in
  its own window on the other screen and the panel stays with you. "Zakończ koncert"
  in the panel closes it.
- **One screen, or a mirrored one:** the concert covers the panel. Move the mouse to
  see the buttons: guitar, piano, sound. Space taps a rhythm, Enter sends it, Esc
  leaves. You can also play from a phone.
- **In a browser** (`myco panel`): drag the browser window to the TV first, then click.

### As an app

```bash
pip install -e ".[app]"          # once
myco app --simulate              # opens its own window instead of a browser tab
myco app --simulate --shortcut   # Windows: puts a shortcut on the desktop
```

The window shows the same panel and takes the same options as `myco panel`. The
piano and the microphone work without asking for permission, because the window
shows only the program's own page. Closing the window ends the session and the
program; an unfinished turn is lost, everything recorded so far is saved. With
real mycelium the window asks before it closes. The phone view works the same.

The shortcut starts the app without a terminal and remembers the other options,
for example `myco app --host 192.168.1.42 --shortcut`. When something goes wrong,
a message shows the reason; the details are in `.mycelial-orchestra/app.log` in
your home folder. On Windows the window uses WebView2, which is part of Windows 11.
On Linux and macOS `pywebview` may need [extra
packages](https://pywebview.flowrl.com/guide/installation.html).

### Connecting the real board

In `myco panel` and `myco app`, the button "Podłącz grzybnię" opens a wizard that
takes you from the simulation to living mycelium, without a terminal:

1. **Board.** It finds the ESP32 on USB by itself, or in the home Wi-Fi network, and
   checks that the right firmware is inside. If not, it shows the exact commands.
2. **Connections.** For about 20 seconds it listens to every input and says what is
   wrong and which wires to check: a wrong ADDR switch, a silent module, a loose
   wire, a needle without contact. First with resistors, then with needles.
3. **Mycelium.** It ends the simulation, saves it and starts a new session in the
   same window. "Słuchaj grzybni" records without any stimulus and is the right
   choice for the first setup. Playing needs the stimulus hardware and a separate
   confirmation.

The wizard uses `configs/koszyk1.toml`; `--config` changes that. It never sends a
pulse while checking and does not change any safety limit. With needles on a USB
cable it refuses to start while the laptop is charging. If the board disappears
during the switch, the program goes back to the simulation.

**What it cannot see.** The board measures voltage, not contact. A resistor that
fell out can look the same as one that is in place, and a disconnected needle can
look like a resistor, so the wizard asks you to look at those wires yourself. The
thresholds are estimates. The wizard has been tested with the real firmware running
on an emulated board (`tests/board`), but never with a physical ESP32.
To try it without a board on Linux: `python tests/try_wizard.py`.

## Playing an instrument

```bash
myco panel --simulate            # or: myco app --simulate
```

| Instrument | How to connect it |
|------------|-------------------|
| **Piano with USB (MIDI)** | plug in the cable, click "Podłącz pianino" and play |
| **Guitar, acoustic piano** | click "Nagraj gitarę" and play to the laptop's microphone |
| **A recording from a phone** | "Albo wgraj nagranie" takes m4a, mp3 and wav |

A phrase lasts up to 30 seconds and ends after two seconds of silence, so you do
not have to touch the computer while playing. The program shows what it heard:
the notes, the key and the pulses it will send. "Posłuchaj" plays it back,
"Zagraj to grzybni" sends it. MIDI works in Chrome, Edge and other
Chromium-based browsers. If the browser blocks it, allow it with the icon next to
the address bar. The microphone and MIDI work only on the computer that runs the program, because
browsers do not give them to pages opened over plain HTTP; on a phone, record
with any voice recorder and upload the file.

**What reaches the mycelium.** Mycelium has no ears, so the music is translated
into pulses:

| In the music | In the pulses |
|--------------|---------------|
| when a note starts | when a pulse comes |
| loudness | pulse voltage, from 4/9 to the full amplitude |
| pitch (in a chord, of the loudest note) | pulse length, from 1/3 (high) to full (low) |

The phrase is laid out on 32 slots and stretched to two minutes, the same
stimulus time as before. You do not need a metronome: the program finds the grid
that fits your playing best. Loudness and pitch can only weaken a pulse, never
exceed the configured voltage or length.

**The answer.** Mycelium responds over minutes, so you take turns. After the
listening phase you hear your phrase and then the response, sped up 30 times, in
the same key and tempo, each box in the register of its instrument. The key and the
scale are chosen by the program from your playing. The mycelium's voltage decides
which note of the scale sounds, when and how loud.

**Your repertoire.** Every phrase you send is saved in the `frazy/` folder of the
session and appears under "Twoje frazy"; click it to play it again. Repeats
matter: one turn proves little, ten turns of the same riff can be averaged. From
three phrases on, the AI chooses only among them. A full experiment on your own
music, with random choice as the comparison and killed controls:

```bash
myco phrase riff1.wav song.mid --save phrases --listen heard   # check what it hears
myco run --port COM3 --phrases phrases --turns 36 --days 3 --out data/my-music
```

On the simulator, with ten made-up phrases and 150 turns, the AI's choices beat
random ones by 0.41 standard deviations in the second half (60 runs, standard
error 0.04; one run in twenty was negative). That is less than with the ready-made
rhythms. More varied phrases give it more to choose from.

**In the terminal:**

```bash
pip install -e ".[live,midi]"                     # microphone, speaker, MIDI
myco play --host 192.168.1.42 --input midi --sound speaker
```

`--input mic` listens to the microphone, `--input keys` lets you tap on a key.
Instead of playing you can type a pattern (`x..x..x.`), the name of a phrase,
`ai`, `cisza` (silence) or `koniec` (end). Recording continues while you play and
think, so the silence only gets longer. When you use the microphone, wear
headphones, or it will hear the fungus too.

Between phrases you hear single notes from the current voltage level. During the
pulses and for one minute after them the instrument stays silent, because it
would be the electronics playing. `--record file.wav` saves what you hear.
`--sound` and `--record` also work in `myco run` and `myco listen`.

Turns played by a person carry their own label in the data (`human`) and are left
out of the comparison between the AI and random choice.

**How well it hears.** On test phrases played with sampled piano and guitar
sounds, the start of the notes was found almost always (98–100%) and the notes
of melodies in 97–99% of cases. An electric guitar often got extra notes an
octave up. In chords the program finds about a third of the notes, but
usually enough to name the key. It has not been tried on a real instrument in a
real room. Notes from a MIDI piano arrive exactly as played.

## Experiment guard

A recording lasts for days, so the program watches it. Once a minute it checks
every box and the surroundings:

| Problem | How it is recognised |
|---------|----------------------|
| an electrode fell off | noise far above the usual level of this box, or a saturated input |
| a needle was moved | the voltage level jumps within two seconds and stays there |
| the substrate may be drying | humidity 12 points below the first hour |
| too hot | a warning at 26°C; above 28°C the rhythms stop until it cools down |
| no connection | the board stops sending data |
| no data, a frozen reading, a full disk | directly |

You hear about a problem once, when it goes away, and every 6 hours if it lasts.
Every 12 hours a short "Wszystko gra" (all is well) arrives. The thresholds are
in the `[guard]` section of the configuration. They are guesses to be corrected
after the first days with real mycelium.

**Notifications on a phone** go through the free app [ntfy](https://ntfy.sh),
without an account. Run `myco notify` once and enter the topic it prints in the
app. From then on every measurement with hardware sends alerts; on the simulator
add `--notify`. The topic works like a password: whoever knows it can read the
messages, which pass through the ntfy.sh server. It is stored in your home
folder, not in the repository. `myco notify --off` turns notifications off.

**After an interruption.** When the connection drops, the program keeps trying
until the board comes back. The gap stays in the recording as missing data, and
an interrupted turn is played again from the start with the same rhythm. If the
program or the computer itself stopped, run the same command with `--resume` and
the same `--out`. The recording continues, and the AI returns exactly to where
it was. While an electrode is off, its box does not count towards the reward, so
the AI does not learn from noise.

Faults can be rehearsed on the simulator:

```bash
myco listen --simulate --hours 6 --fault electrode:live2@1 --fault disconnect@3+0.5
```

**What the guard does not see.** There is no moisture sensor in the substrate:
drying is inferred from the humidity of the air at the sensor. And when the
laptop itself loses power, nobody is left to send an alert. The sign is then the
missing "Wszystko gra".

## Fungal ear

```bash
myco ear --simulate --rounds 36              # a trial on the simulator
myco ear --port COM3 --out data/ucho --panel   # 48 h with real mycelium
myco ear --session data/ucho                 # recompute the result
```

The program plays four rhythms in random order. A model then looks **only at the
response** and guesses which of them was played. Guessing blindly gives 25%. If
living mycelium gives the rhythm away more often than killed mycelium and bare
substrate, its signal carries a trace of the *pattern* of hits. This is stronger
evidence than "the signal grew after a stimulus".

![Fungal ear during a measurement](docs/images/ear.jpg)

Three things keep the result honest:

- **Equal dose.** Every rhythm has four hits, so counting pulses is not enough.
  The program rejects a set with unequal rhythms.
- **Rounds.** Each round contains every rhythm once, so the ageing of the sample
  does not reveal the answer. A round with a gap or a broken electrode is left
  out as a whole.
- **No peeking.** The model never guesses a turn from a round it learned from.
  The p-value comes from shuffling the labels within rounds, exactly the way the
  order was drawn.

The verdict is positive only if living mycelium is guessed above chance **and**
better than each control group separately. If all boxes give the rhythm away
equally, the report says that the ear may be hearing the electronics.

**How long it takes.** On the simulator, 36 rounds (48 hours) gave a positive
verdict in 45 of 60 runs, and living mycelium was guessed correctly in 43% of
turns. With mycelium that does not respond, none of 60 runs gave a false positive
verdict. The real effect may be weaker or absent, so a negative result after 48
hours is not proof that the mycelium does not hear.

The panel shows a running score while the measurement lasts. It learns only from
earlier rounds and is there to watch; the conclusion comes from the report
`ucho.md`.

## What the mycelium liked

Click "Co polubiła grzybnia" in the panel. The screen shows which phrases this
sample responds to most strongly, how the controls did on the same phrases, and
how it changes from day to day. It is computed from the recorded turns, so it
also works for a measurement that is still running.

![What the mycelium liked: a ranking of phrases next to the controls](docs/images/likes.jpg)

It names a favourite only when all of this holds:

- the phrase was played at least 3 times and there were at least 3 silent turns,
- living mycelium responds more than killed mycelium **and** more than bare
  substrate, each compared separately,
- the phrase stands out from the others in a permutation test with Holm
  correction, shuffled within days,
- the controls do not tell the phrases apart. If they do, it may be the
  electronics, and the screen says so.

Otherwise it says what is missing. **Every box may like something else.** The
average over the boxes then shows no favourite, so you can pick a single box.

**Days.** A change needs at least 6 turns of the same phrase on different days.
For the whole sample the unit is a block of about 4 hours, because neighbouring
turns resemble each other. The screen does not know the cause of a change: it
can be habituation, drying or moved electrodes.

**Which recordings.** Sessions with real mycelium from the same folder and with
the same settings are combined, on the assumption that the boxes still hold the
same samples; you can also choose only the current session. Simulator sessions
are marked as simulated and are never combined, neither with real ones nor with
each other. To see several days at once:

```bash
myco run --simulate --days 5 --turns 72 --out data/five-days   # a few minutes at most
myco panel --simulate     # then choose that session under "Dane"
```

On artificial data in which every phrase worked equally well, the screen named a
wrong favourite or least favourite in about 3 to 7% of 200 runs. In a five-day
simulated session the ranking of a single box agreed with the hidden taste of
that box (rank correlation 0.68 to 0.89 in the four boxes). It has not been
tried on real mycelium.

## What one turn looks like

```
│ silence 5 min │ rhythm 2 min │ listening 10 min │ rest 3 min │
  ↑ baseline      ↑ cut from     ↑ response         ↑ still recording
                    analysis       (minus 1st min)
```

The stimulus phase is left out of the analysis entirely, and the first minute of
the listening phase is cut as well (`analysis.guard_s`). The reason is concrete:
the pulses leave an electrical artifact that is visible **in the control boxes
too**. Without this cut, the group comparison would measure the electronics
instead of the mycelium. The simulator showed exactly that: killed mycelium
"responded" more strongly than living mycelium.

A rhythm is eight slots of 5 seconds, repeated three times, which makes exactly
120 seconds, the length of the stimulus phase. A hit is a biphasic ±0.5 V pulse.
A phrase from an instrument has 32 slots of 3.75 seconds, played once, which is
also 120 seconds.

## How the response is measured

1. Short gaps in the data are filled, longer ones stay as gaps.
2. Drift is removed with a running median over 10 minutes. The window has to be
   clearly longer than a single spike (tens of seconds to a few minutes),
   otherwise the filter eats the very thing we want to measure. The test
   `test_za_krotkie_okno_zjada_odpowiedz` guards this.
3. A metric is computed in a window before and after the stimulus. The default
   metric, `activity`, is the mean absolute voltage change in mV per minute;
   `spike_rate`, `spike_amplitude` and `range` are also available.
4. Response of a turn = (after) − (before), expressed in standard deviations of
   the **silent** turns of the same channel. Every fifth turn is silent precisely
   to provide this reference. The first few silent turns can come out almost
   identical by chance, which would make an ordinary response look huge, so early
   on the spread of all turns counts too. Its weight falls with every silent turn.
5. Groups are compared with a permutation test with Benjamini–Hochberg
   correction, together with Cliff's delta and a bootstrap confidence interval.

Spikes are detected with a threshold based on the MAD (median absolute
deviation) and not on the standard deviation, because the spikes themselves
would otherwise raise the threshold.

## How the AI works

The model is a **Bayesian linear regression** on rhythm features with a
forgetting factor. Rhythms are chosen by **Thompson sampling** or **UCB**. There
is no neural network and no graphics card is needed, because the problem is not
the size of the data but the lack of it: one turn takes 20 minutes, so there are
at most 72 trials a day, and the mycelium's response changes from day to day.

Rhythm features: density, longest gap, mean gap, regularity of gaps, syncopation,
clustering of hits and the weight of the first half. Two context features are
added:

- **recency** — whether this rhythm was played a moment ago,
- **fatigue** — how often it has been played lately.

Without these two features the agent plays the best rhythm over and over and the
mycelium gets used to it. On the simulator (60 runs of 150 turns) the advantage
over random choice then drops from +0.52 standard deviations to zero.

Rewards are scaled by the median and MAD and then clipped to ±4. Responses have a
heavy tail, so without this step the model would learn mainly from outliers.

**How much it gives.** In the second half of a session on the simulator, the
rhythms chosen by the AI evoke a response stronger than random ones by 0.52
standard deviations on average (60 runs, standard error 0.04). About one run in
twenty comes out negative, so a single session settles nothing. This is a result of the
simulator, not of the mycelium.

By default the agent maximizes the mean over the boxes with living mycelium. You
can train it on a single box: `reward_channel = "live1"` in the `[ai]` section or
`myco run --reward-channel live1`. The report then judges criterion 3 on the same
box. The advantage is similar (+0.65, standard error 0.08) but the results vary
more: one run in five comes out negative.

The comparison with random choice alternates every other turn instead of using
separate days, because otherwise the time of day or the age of the sample could
explain the difference. The agent also learns from the random turns, since they
are the same measurements of the same mycelium; the comparison is about **who
chooses** the rhythm.

## What the report shows

`myco report` computes the four success criteria from the project plan:

| # | Criterion | When it says YES |
|---|-----------|------------------|
| 1 | It plays | continuous recording, less than 5% of data missing |
| 2 | It responds | living mycelium responds more strongly than **every** control, after correction for multiple testing |
| 3 | It learns | AI rhythms give a stronger response than random ones (also split into the first and second half of the session) |
| 4 | It changes | after a few days the response to the same rhythms changes more than in the controls |

The report also gives the correlation of the response with temperature and
humidity. Values close to zero mean that the fungus is playing, not the weather.

**An honest note on sample size.** With 4 living and 2 control boxes, the
smallest possible p of a permutation test at the level of boxes is 1/15, about
0.067. It cannot reach p < 0.05 even with a perfect difference. Criterion 4
therefore runs two tests: at the level of boxes (honest but weak) and at the
level of (box, rhythm) pairs (more trials, but pairs from the same box are not
independent). The report shows both and says which one decided. A strong result
here needs more boxes. `myco power` suggests the number of turns.

## Hardware and firmware

Wiring, channel map, pins and the dry run: [docs/hardware.md](docs/hardware.md)
(in Polish).

The firmware (PlatformIO, `firmware/esp32/`) uses no external libraries. The
ADS1115 and SHT31 drivers are written on top of plain `Wire`, so that the build
does not depend on other people's versions.

```bash
cd firmware/esp32
pio run -t upload          # flash over USB
pio device monitor -b 230400
```

The protocol logic can be checked without a board:

```bash
g++ -std=c++17 -I src test_native/test_protocol.cpp src/protocol.cpp -o mo_test && ./mo_test
```

`tests/test_firmware_protocol.py` compiles the same code and checks that the
firmware accepts exactly the commands the Python side generates, and rejects
those that break the safety limits. If you change the protocol on one side only,
this test fails.

## Electrical safety

Current flows into the mycelium, so these rules are not a formality.

1. **Nothing from the mains.** Power the ESP32 from a power bank and run the
   laptop on battery. A switching power supply in the measurement path means
   50 Hz interference and a possible leakage current through the sample.
   **A piano on a USB cable counts too:** if it runs from a mains adapter, it
   connects the laptop to the mains. Then connect the ESP32 over Wi-Fi
   (`--host`) and power it from the power bank, or run the piano on batteries.
2. **A 10 kΩ resistor in every stimulus line.** At 0.5 V it limits the current to
   50 µA even if the electrodes are shorted. The program rejects a configuration
   with a resistor below 1 kΩ.
3. **A 1.5 V amplitude limit, enforced in three places:** in the configuration
   (`max_amplitude_v`), in the ESP32 driver on the computer
   (`ABSOLUTE_MAX_AMPLITUDE_V`) and in the firmware itself (`kMaxAmplitudeMv`).
   The board rejects too high a voltage even if the computer sends it. Start at
   ±0.5 V and go higher only if stage 4 shows nothing.
4. **A biphasic, symmetric pulse** that returns to the common potential after
   every hit. This limits electrolysis and metal deposits on the needles. The
   firmware does not allow a pulse longer than 200 ms or voltage switched on for
   more than 10% of the time.
5. **Do not touch the electrodes while the system is running.** The person plays
   an instrument or a keyboard, not the electrodes.
6. **Stopping is immediate.** Ctrl+C ends the current turn and sends the board
   the `Z` command, which turns the outputs off and disconnects the multiplexer.
   Closing the program does the same.
7. **Temperature limit.** The program stops the stimuli when the substrate
   exceeds 28°C, because mycelium is damaged above 30°C. Recording goes on and
   the rhythms return once it cools down by a degree. The firmware also warns
   in the log.
8. **Do not eat mushrooms from boxes with electrodes.**

## Biological safety

- Spores of cultivated mushrooms can cause allergic inflammation of the lungs.
  Ventilate the room, remove the fruiting bodies before the caps flatten, and do
  not keep samples in the bedroom. If you have asthma or a persistent cough,
  stop and see a doctor.
- Wear gloves and an FFP2 mask when opening the boxes.
- Throw away moldy (green) samples closed; do not open them at home.
- Open a pressure cooker only after it has cooled down and lost its pressure.

## Assumptions and what this code does not know

The program was written before any hardware was bought, so it makes assumptions.
They are listed here so that they can be corrected once real data exists.

**Hardware**

- An ESP32 with the ESP-WROOM-32 chip (the S3 and C3 versions have no analog
  outputs), four ADS1115 modules at addresses 0x48–0x4B, a CD74HC4067
  multiplexer, an SHT31 sensor, stainless steel needle electrodes.
- Eight boxes: 4 living mycelium, 2 killed, 2 bare substrate. The channel map is
  in `configs/default.toml`, not in the code. `configs/koszyk1.toml` describes
  the smaller first setup with one ADS1115 module.
- Sampling at 1 Hz, range ±0.256 V (one bit is 7.8 µV), 8 measurements averaged
  per channel.

**Mycelium signal** (these numbers are the least certain)

- Voltage spikes of a few millivolts, lasting tens of seconds to a few minutes,
  rare (a few per hour).
- Slow baseline drift over hours.
- The response to a stimulus appears with a delay and fades within a few minutes.
- Habituation to a repeated rhythm and a slow change of "preferences" from day to
  day.

These assumptions are written down in the simulator (`devices/simulator.py`) and
nowhere else. The simulator **does not pretend to be biology**; it reproduces the
signal properties that the software has to handle. If real mycelium turns out to
be different, you correct one file and the tests show what stopped working.

**What this code does not know**

- How the real board will behave. The firmware compiles and the protocol is
  tested against a fake board, but nothing has run on a physical ESP32 yet. The
  speaker, the microphone, a MIDI piano and the panel on a physical phone have not been checked
  either; the panel and the app window were tested on the simulator.
- Whether the mycelium will respond to ±0.5 V at all. That is why the simulator
  has `--response-strength 0`: the "stage 4 failed" scenario has to pass through
  the whole program just as smoothly.
- Whether a stronger stimulus will be needed, and whether electrical pulses or
  tapping (`mode = "tap"`) will win. Both modes are implemented.
- Whether loudness and pitch turned into voltage and pulse length mean anything to
  the mycelium. The simulator responds to loudness and ignores pitch; both are
  assumptions. The AI looks only at the rhythm of a phrase.
- Which rhythm features matter to the mycelium. The list is a guess; if real
  mycelium responds to something else, add a feature in `rhythms.py`.
- Which scale and timbre will sound good. `--scale` offers six scales.

**What is not in the code because it depends on the person**

- The Wi-Fi network name and password (passed through environment variables when
  building the firmware, not kept in the repository).
- The musical style and the choice of sounds for a concert.
- The protocol of a blind test with listeners; the program only gives the order
  of recordings (`sonify.blind_test_pairs`).

## Repository layout

```
configs/default.toml          configuration: channels, turn times, stimulus, AI
configs/koszyk1.toml          the first, smaller setup: one box and one resistor
docs/hardware.md              wiring and the dry run (in Polish)
firmware/esp32/               firmware (PlatformIO) + protocol test in C++
src/mycelial_orchestra/
    config.py                 configuration and safety limits
    rhythms.py                rhythms and their features
    devices/                  simulator, ESP32, protocol, transport, reconnecting
    recording.py              writing and reading sessions
    analysis.py               signal, spikes, responses, group comparison
    stats.py                  permutation tests and effect sizes
    drift.py                  memory test, AI versus random choice
    ai/                       model, agents, turn plan
    transcribe.py             guitar or piano recording → notes
    phrase.py                 a phrase: key, tempo, pulses for the mycelium
    instruments.py            microphone, MIDI piano, repertoire
    live.py                   live playing: input in the terminal, speaker, MIDI
    panel.py, web/            live panel: server and page
    album.py                  past sessions: list, listening, MP3
    concert.py                concert mode: phrases of all sessions
    wizard.py                 wizard: find the board, check electrodes, go live
    app.py                    the panel in its own window, desktop shortcut
    guard.py                  detecting faults during a recording
    notify.py                 notifications on a phone (ntfy)
    ear.py                    guessing the rhythm from the response
    preferences.py            which phrases the sample responds to, day by day
    listeners.py              how sound, panel, guard and ear hook into a measurement
    orchestra.py              instruments and volumes of the boxes
    sonify.py                 MIDI and WAV
    experiment.py             turn loop
    report.py                 report with the success criteria
    cli.py                    the myco command
tests/                        tests, all without hardware
```

## Development

```bash
pytest -q                     # all tests (about four minutes)
pytest -q -m "not slow"       # without the tests that simulate hundreds of turns
ruff check src tests && ruff format --check src tests
```

CI (GitHub Actions) runs the tests on Python 3.11, 3.12 and 3.13, compiles the
firmware protocol, builds the firmware for the ESP32 and runs the whole
experiment on the simulator, including the fungal ear with a dropped connection,
saving the reports as an artifact.

License: MIT.
