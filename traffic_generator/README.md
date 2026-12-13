# Traffic generator for Opulent Voice

Scripts that make Interlocutor stations send realistic traffic to each other, and write down what was sent and what was heard, so that the two can be compared afterwards.

It is an instrument first. The content used so far is recorded Apollo 9 voice, which makes it pleasant to listen to, but the purpose is to measure how Opulent Voice behaves under sustained use and to find bugs that lose data.

The traffic source is a **robot operator**: a script that presses Push to Talk on Interlocutor's own web page and plays a recording into a virtual microphone. It builds no frames and does not talk to Interlocutor directly, so the whole stack is exercised, the same way a person would exercise it.

**Status, December 2026:** voice only, driven through the web interface. Tested with two stations (a Raspberry Pi 5 and an Ubuntu laptop) through the Locus conference server over a local network. Nothing here has been tested over the air yet.

## The scripts

| Script | What it does | Writes |
|---|---|---|
| `make_cue_sheet.py` | Makes a schedule (a cue sheet) from a list of clips, a list of stations, and pacing settings | the cue sheet |
| `robot_ptt.py` | Presses Push to Talk and plays clips, either from a list on the command line or from a station's part of a cue sheet | the sent log |
| `observer.py` | Listens to a running Interlocutor the way its web page does, and records every voice transmission and chat message the station hears | the heard log |
| `check_station.py` | Checks that a station is ready for a run: sound setup, tools, clock, Interlocutor's station identifier, and clips. Changes nothing. | nothing | 
| `score_run.py` | After a run, lines up every station's sent log with every other station's heard log | the results file |

A station that only listens needs only `observer.py`.

## How a run works

There is no conductor. Every station is given the same cue sheet and the same start time, and follows its own clock.

1. Make a cue sheet once, on any machine that has the clips.
2. Copy the sheet to every station. Every station needs the same clips.
3. Start an observer on every station.
4. Start a robot on every station that transmits, all with the same `--start-at`.
5. Afterwards, collect the cue sheet, one sent log per transmitting station, and one heard log per station. Together these are the run record.

Stations do not listen before they transmit. The cue sheet decides who talks when, so the sheet is where taking turns and any deliberate cut-ins ("doubling") are planned. The same clips, stations, pacing settings and seed always give the same sheet, which makes a run repeatable.

## Setting up a station

A station is a machine running Interlocutor with its web interface. To transmit by robot it also needs a virtual microphone, a browser with its driver, and the clips.

### 1. Install the robot's dependency

In the Python environment you will run the robot from:

```
pip install -r traffic_generator/requirements.txt
```

The robot drives Chrome or Chromium through Selenium.

- **Raspberry Pi OS:** `sudo apt install chromium-chromedriver`
- **Ubuntu with Google Chrome:** nothing more. Selenium fetches a matching driver the first time, which needs an internet connection.

The robot plays audio with `paplay`. If it is missing: `sudo apt install pulseaudio-utils`.

### 2. Create a virtual microphone

Interlocutor takes its audio from the sound input of the machine it runs on. The web page never supplies audio. So the robot plays its clips into a virtual microphone, and that virtual microphone is made the default input.

First note the current defaults, so you can put them back:

```
pactl info | grep -i default
```

Then:

```
pactl load-module module-null-sink sink_name=robot_mic
pactl set-default-source robot_mic.monitor
pactl info | grep -i default
```

`load-module` prints a number; note it. After the last command, the default source must be `robot_mic.monitor`, and the default sink must **not** be `robot_mic`. If it were, received audio would loop back into the transmitter.

This works the same on PipeWire (Raspberry Pi OS) and PulseAudio (Ubuntu).

### 3. Point Interlocutor at it

Interlocutor's audio setup tests the input by listening for sound, and a silent virtual microphone fails that test. So loop a clip into it while you run the setup:

```
while true; do paplay --device=robot_mic some_clip.wav; done
```

Run Interlocutor's audio setup and choose **pulse** for the input and the output. Then stop the loop.

Check that Interlocutor is attached:

```
pactl list short sources
pactl list short source-outputs
```

Interlocutor's stream (one channel, 48,000 samples per second) should show the source number of `robot_mic.monitor`.

### 4. To undo

```
pactl set-default-source <the source you noted>
pactl unload-module <the number load-module printed>
```

While the virtual microphone is the default input, a person cannot talk through that station by voice.

### 5. Things to check before a run

- **Keepalives when Locus is in the path.** Locus removes a station it has not heard from within its timeout, and a station that only listens is never heard from. Set `target_type: computer` in the station's configuration file so that it sends keepalives. Check the file itself.
- **Clocks.** Every station's clock must agree. The robot reports whether the machine says it is synchronized to network time.
- **Station identifiers.** The `--station` given to the robot must be the identifier Interlocutor is using. The robot does not check this yet.

## Checking a station before a run

On each station:

`python3 check_station.py --station W6ORI-CDR --clips-dir ~/clips --cue-sheet rehearsal.csv`

Add --url http://localhost:8010 if Interlocutor's web interface is not on port 8000.

Each line says OK, NOTE or PROBLEM. It checks that the virtual microphone is the default input and that a program is recording from it, that the robot's tools are installed, that the clock is synchronized, that Interlocutor is running under the station identifier you gave with Push to Talk up, and that this station's clips match the cue sheet.

It also prints a fingerprint of all the clips in the directory. The fingerprint must be the same on every station.

A station that only listens can ignore the sound and clip lines.

## Clips

Clips are WAV files. They are not part of this repository.

The clips used so far were cut from an Apollo 9 recording at every pause of one second:

```
sox recording.wav clips/clip_.wav silence 1 0.1 -30d 1 1.0 -30d : newfile : restart
```

Every station must hold identical copies. The robot checks each clip's length against the cue sheet before it starts.

## Running

### One station, clips from the command line

```
python3 robot_ptt.py clips/clip_0*.wav --gap 2 --headless --sent-log run1_sent.csv
```

Add `--url http://localhost:8010` if Interlocutor's web interface is not on port 8000.

### Several stations from a cue sheet

Make the sheet:

```
python3 make_cue_sheet.py clips/clip_04[1-9].wav clips/clip_050.wav \
    --stations W6ORI-CDR W5NYV-LMP --gap 2 --output rehearsal.csv
```

On each station, start the observer:

```
python3 observer.py --heard-log rehearsal_heard_STATION.csv
```

On each station, start the robot with the same start time, at least half a minute ahead:

```
python3 robot_ptt.py --cue-sheet rehearsal.csv --station W6ORI-CDR \
    --start-at 18:10:00 --clips-dir clips --headless --sent-log rehearsal_sent_STATION.csv
```

Each robot logs "Ready. The start time is in N seconds." once its browser is open and the page is connected.

Stop a robot at any time with Ctrl+C. It releases Push to Talk before it exits. Stop an observer with Ctrl+C when the run is over.

### Doubling

`--doubling 0.3` gives each cue a 30% chance of cutting in on the tail of the cue before it, by a random 0.5 to 3 seconds and never more than half of that clip. `--seed` chooses which cues.

Run any script with `--help` for all of its options.

## Scoring a run with score_run.py

Collect the sent logs and heard logs on one machine, then:

```
python3 score_run.py \
    --sent  run1_sent_cdr.csv run1_sent_lmp.csv \
    --heard W6ORI-CDR=run1_heard_cdr.csv W5NYV-LMP=run1_heard_lmp.csv \
    --output run1_results.csv
```

A heard log does not say which station it was recorded on, so each is given as STATION=FILE.

It prints how each station's sending went, then sent against heard for every pair of stations, then every transmission that was not heard exactly as sent. For each of those it says what else was on the air at the time: whether the listening station was itself transmitting, and which other stations were. Over the air, on one frequency, that is the first thing to look at.

The results file has one row for every transmission and every other station.

## The files

### Cue sheet

Settings are on lines starting with `#`. Then one row per cue:

| Column | Meaning |
|---|---|
| `cue` | cue number, from 1 |
| `offset_seconds` | when Push to Talk is clicked, in seconds from the start time |
| `station` | the station identifier that plays the cue |
| `kind` | `voice` |
| `item` | clip file name |
| `length_seconds` | clip length |
| `doubles_cue` | the cue this one cuts in on, or blank |
| `planned_overlap_seconds` | how much of that cue's tail is talked over |

### Sent log

One row per clip, written by `robot_ptt.py`. The columns that matter most:

| Column | Meaning |
|---|---|
| `frames_low`, `frames_high` | the two frame counts the clip's length allows |
| `frames_sent` | the count on the station's own page for that transmission |
| `planned_ptt`, `late_seconds` | when the sheet said to click, and how late the click was |
| `ptt_down`, `ptt_up` | when the page showed Push to Talk down and up |
| `release_seconds` | from the clip finishing to Push to Talk showing up |
| `result` | `sent`, with `started late` or `released late` where that happened; or why it was skipped or stopped |

A cue is never skipped. A cue the station was not ready for starts as soon as it can, and the log says how late.

### Heard log

One row per voice transmission or chat message, written by `observer.py`. The columns that matter most:

| Column | Meaning |
|---|---|
| `station` | who it was from |
| `started`, `first_audio`, `last_audio`, `ended` | times, to the millisecond |
| `frames` | voice frames heard |
| `longest_gap_seconds`, `longest_gap_after_frame` | the longest wait between two frames, and where it fell |
| `started_by`, `ended_by` | whether the start and stop messages arrived, or the transmission was opened by the first audio or closed by silence |

## Scoring a run

A voice frame is 40 milliseconds. A clip rarely lines up with the frame boundaries, so its length allows two frame counts.

| Check | Meaning |
|---|---|
| Heard equals sent | **The loss test.** Both count the same frames, so there is no slack. |
| Sent is one of the two planned counts | A check on the test setup. One frame under is worth a note, not a failure. |
| Sent differs from planned by more than one frame | Look closer. A pause in the sending station's audio does this. |
| Longest gap near 0.08 seconds | One frame is missing at that point in the transmission |

"Sent" is the count shown on the sending station's own page. It is not a count of frames on the wire.

## Things to know

- **Silent frames are not sent.** Interlocutor discards any frame whose samples are all exactly zero, and a virtual microphone with nothing playing delivers exact zeros. So there are no voice frames between the press and the clip, or between the clip and the release.
- **Keep the release prompt.** A received transmission whose voice stops for 3 seconds before Push to Talk is released cannot be played back on the receiving page (Interlocutor issue 127). The robot releases within a fraction of a second and marks any release slower than 1 second.
- **The robot asks the page for reduced motion.** On a Raspberry Pi 5 the page's animations cost a headless browser about a whole processor core. Use `--animations` to let the page animate.
- **Leave the sending station alone during a run.** Activity on its desktop has delayed a release and paused audio mid-clip.
- **The page's log lives in the page.** It is gone when the page closes and holds only its last 100 entries. The sent and heard logs are the record.

## Not done yet

- Text, images (file transfer) and telemetry (datagrams) as cue kinds
- Quiet periods, and casting clips by role instead of by rotation
- Driving Interlocutor from the command line with a physical Push to Talk line
- More than two stations, and anything over the air
- A check of `--station` against Interlocutor's own identifier
- A script that merges the logs into planned, sent and heard for each cue
