#!/usr/bin/env python3
"""
robot_ptt.py - a robot finger for Interlocutor's web page.

This is the first piece of the traffic generator's actuator. For each clip it:

    1. clicks the Push to Talk button on Interlocutor's web page,
    2. plays the clip into the virtual microphone,
    3. clicks the button again when the clip has finished,
    4. reads from the page how many voice frames the page says were sent,
    5. writes one line to the sent log, saying what it sent and when.

It does not build frames and it does not talk to Interlocutor directly.
It uses the same web page a person uses, so the whole stack is exercised.

Before running:
    - the virtual microphone exists      (pactl load-module module-null-sink sink_name=robot_mic)
    - Interlocutor is running with its web interface, input set to "pulse"

Examples:
    python3 robot_ptt.py clips/clip_002.wav
    python3 robot_ptt.py clips/clip_0*.wav --gap 2 --headless
    python3 robot_ptt.py clips/clip_0*.wav --min-seconds 0.3 --sent-log run1.csv

The sent log is a CSV file, one row per clip. It is the station's own record
of the run, to be compared afterwards with what the other stations heard.
A clip whose Push to Talk came up late is marked "sent (released late)".

Playing a part from a cue sheet:

    python3 robot_ptt.py --cue-sheet rehearsal1.csv --station W6ORI-CDR \
        --start-at 17:45:00 --clips-dir clips --headless

A cue sheet (made by make_cue_sheet.py) lists every cue for every station,
with the time each one starts as an offset from a start time. Every station
is given the same sheet and the same --start-at. Each plays only the rows
that carry its own station identifier, and clicks Push to Talk for each at
the start time plus that cue's offset. It does not listen to the channel.

A cue is never skipped. If the station is not ready at a cue's time, the cue
starts as soon as it can, and the sent log records how late it was. A cue
that started half a second or more late is marked "started late".

Give --start-at at least half a minute ahead, so the browser is open and the
page is connected before the first cue. The station's clock must agree with
the other stations' clocks; the robot reports whether this machine says its
clock is synchronized to network time.

The robot's browser asks the page for reduced motion, so the page does not
animate. On a Raspberry Pi 5 the page's animations cost the robot's browser
about one whole processor core (measured 12 December 2026). Use --animations
to let the page animate as it does for a person.

Stop it at any time with Ctrl+C. It releases Push to Talk before it exits.
"""

import argparse
import csv
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait


PTT_BUTTON_ID = "ptt-button"

# Opulent Voice sends one voice frame every 40 milliseconds.
SECONDS_PER_FRAME = 0.040

# A WAV file with a header and no sound is 44 bytes. Anything this small is
# an empty clip, and keying up for it would only make an empty transmission.
SMALLEST_USEFUL_CLIP_BYTES = 1000

# Normally Push to Talk comes up 0.2 to 0.6 seconds after a clip finishes.
# Interlocutor's page gives up on a received transmission after 3 seconds
# without voice (Interlocutor issue 127), so a release slower than this is
# marked in the sent log well before it gets that far.
LATE_RELEASE_SECONDS = 1.0

# Waking up for a cue takes a few thousandths of a second. A cue whose click
# comes this long after its planned time is marked in the sent log.
LATE_START_SECONDS = 0.5

# A clip's length must match the cue sheet this closely, or it is a different
# clip from the one the sheet was made with. The sheet rounds to milliseconds.
CLIP_LENGTH_TOLERANCE_SECONDS = 0.002

# After Push to Talk comes up, the page writes a line to its Web Interface
# Log saying how many voice packets the transmission held. Wait this long for it.
SENT_COUNT_WAIT_SECONDS = 3.0

# Tells Chromium to report "prefers reduced motion" to the page.
REDUCED_MOTION_BROWSER_OPTION = "--force-prefers-reduced-motion"

# Where Raspberry Pi OS and Debian usually put the browser driver.
USUAL_CHROMEDRIVER_PLACES = [
    "/usr/bin/chromedriver",
    "/usr/lib/chromium-browser/chromedriver",
    "/usr/lib/chromium/chromedriver",
]

SENT_LOG_COLUMNS = [
    "number",          # position of the clip on the command line (or among this station's cues), from 1
    "cue",             # cue number from the cue sheet; empty when not playing from a sheet
    "station",         # station identifier from the cue sheet; empty when not playing from a sheet
    "clip",            # the file that was played
    "clip_seconds",    # length of the audio, from the file's header
    "frames_low",      # fewest voice frames the clip can occupy
    "frames_high",     # most voice frames the clip can occupy
    "frames_sent",     # voice frames this station's own page counted for the transmission
    "planned_ptt",     # when the cue sheet said to click Push to Talk; empty without a sheet
    "late_seconds",    # how long after planned_ptt the click was made; empty without a sheet
    "ptt_down",        # when the page showed Push to Talk down
    "ptt_up",          # when the page showed Push to Talk up again
    "held_seconds",    # ptt_up minus ptt_down
    "release_seconds", # from the clip finishing to Push to Talk showing up
    "result",          # sent, sent (started late), sent (released late), skipped (and why), or stopped (and why)
]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def log(message):
    """Print one line with the time, so runs can be compared afterwards."""
    now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    print(f"[{now}] {message}", flush=True)


def timestamp(moment):
    """A date and time to the millisecond, for the sent log."""
    return moment.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


# ---------------------------------------------------------------------------
# Clips
# ---------------------------------------------------------------------------

def wav_seconds(path):
    """
    Length of a WAV file's audio in seconds, read from its header.

    Reads the header directly, because Python's own wave module (before
    Python 3.12) refuses the 24-bit files that sox writes.
    """
    with open(path, "rb") as wav_file:
        riff_tag, _, wave_tag = struct.unpack("<4sI4s", wav_file.read(12))
        if riff_tag != b"RIFF" or wave_tag != b"WAVE":
            raise ValueError("not a WAV file")

        bytes_per_second = None
        while True:
            chunk_header = wav_file.read(8)
            if len(chunk_header) < 8:
                raise ValueError("no audio data found")
            chunk_name, chunk_size = struct.unpack("<4sI", chunk_header)
            padded_size = chunk_size + (chunk_size % 2)   # chunks are padded to an even length

            if chunk_name == b"fmt ":
                format_chunk = wav_file.read(padded_size)
                bytes_per_second = struct.unpack("<I", format_chunk[8:12])[0]
            elif chunk_name == b"data":
                if not bytes_per_second:
                    raise ValueError("audio data came before the format")
                bytes_left_in_file = os.path.getsize(path) - wav_file.tell()
                audio_bytes = min(chunk_size, bytes_left_in_file)
                return audio_bytes / bytes_per_second
            else:
                wav_file.seek(padded_size, os.SEEK_CUR)


@dataclass
class Clip:
    """One recording to send, and what is known about it before sending."""
    number: int                  # position on the command line, counting from 1
    path: str
    seconds: Optional[float]     # None if the length could not be read

    # Only filled in when the clip is a cue from a cue sheet.
    cue: Optional[int] = None              # cue number in the sheet
    station: str = ""                      # station identifier that plays it
    offset_seconds: Optional[float] = None # when to click, from the start time

    @property
    def frames_low(self):
        """
        Fewest 40 millisecond frames the clip can occupy.

        A clip rarely starts exactly on a frame boundary, so it occupies
        either this many frames or one more.
        """
        if self.seconds is None:
            return None
        return math.ceil(self.seconds / SECONDS_PER_FRAME)

    @property
    def frames_high(self):
        if self.frames_low is None:
            return None
        return self.frames_low + 1


def load_clip(number, path):
    """Read what we can about a clip. A clip whose length cannot be read is still sent."""
    try:
        seconds = wav_seconds(path)
    except (OSError, ValueError, struct.error):
        seconds = None
    return Clip(number=number, path=path, seconds=seconds)


def reason_to_skip(clip, min_seconds):
    """Return why a clip should not be sent, or None if it should be."""
    if not os.path.isfile(clip.path):
        return "no such file"
    if os.path.getsize(clip.path) < SMALLEST_USEFUL_CLIP_BYTES or clip.seconds == 0:
        return "empty"
    if clip.seconds is not None and clip.seconds < min_seconds:
        return f"shorter than {min_seconds} seconds"
    return None


# ---------------------------------------------------------------------------
# The cue sheet
# ---------------------------------------------------------------------------

def read_cue_sheet(path):
    """
    Read a cue sheet made by make_cue_sheet.py.

    Lines starting with '#' hold the sheet's settings and are passed over.
    Returns every cue for every station, as a list of dictionaries.
    """
    with open(path, newline="") as sheet:
        cue_lines = [line for line in sheet if not line.startswith("#")]
    return list(csv.DictReader(cue_lines))


def load_station_cues(sheet_path, station, clips_dir):
    """
    Pick out this station's cues and check them against the clips on this machine.

    Everything is checked before the run starts. A missing clip, or one whose
    length differs from the sheet, stops the robot here, because a cue that
    fails in the middle of a run cannot be told apart from a lost transmission.
    """
    all_cues = read_cue_sheet(sheet_path)
    own_cues = [cue for cue in all_cues if cue["station"] == station]
    if not own_cues:
        stations_in_sheet = sorted({cue["station"] for cue in all_cues})
        sys.exit(f"The cue sheet has no cues for {station}. "
                 f"Its stations are: {' '.join(stations_in_sheet)}")

    clips = []
    problems = []
    for number, cue in enumerate(own_cues, start=1):
        if cue["kind"] != "voice":
            problems.append(f"cue {cue['cue']}: this robot plays voice cues, not {cue['kind']!r}")
            continue

        path = os.path.join(clips_dir, cue["item"])
        clip = load_clip(number, path)
        clip.cue = int(cue["cue"])
        clip.station = station
        clip.offset_seconds = float(cue["offset_seconds"])
        clips.append(clip)

        sheet_seconds = float(cue["length_seconds"])
        if not os.path.isfile(path):
            problems.append(f"cue {clip.cue}: no such file: {path}")
        elif clip.seconds is None:
            problems.append(f"cue {clip.cue}: could not read the length of {path}")
        elif abs(clip.seconds - sheet_seconds) > CLIP_LENGTH_TOLERANCE_SECONDS:
            problems.append(f"cue {clip.cue}: {path} is {clip.seconds:.3f} seconds here, "
                            f"but {sheet_seconds:.3f} in the cue sheet")

    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        sys.exit("The cue sheet and the clips on this machine do not match. Not starting.")
    return clips


def parse_start_time(text):
    """
    Turn --start-at into a date and time on this machine's clock.

    Accepts 17:45:00 or 17:45 (today), or 2026-12-12 17:45:00.
    A time that has already passed is refused, never moved to tomorrow.
    """
    now = datetime.now()
    start = None
    for time_format in ("%H:%M:%S", "%H:%M"):
        try:
            time_of_day = datetime.strptime(text, time_format).time()
            start = datetime.combine(now.date(), time_of_day)
        except ValueError:
            pass
    if start is None:
        try:
            start = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            sys.exit(f"Could not read --start-at {text!r}. "
                     "Use 17:45:00, 17:45, or \"2026-12-12 17:45:00\".")
    if start <= now:
        sys.exit(f"--start-at {text} has already passed on this machine "
                 f"(it is {now.strftime('%H:%M:%S')}). Choose a time a little ahead.")
    return start


def wait_until(moment):
    """Sleep until this machine's clock reaches the given moment."""
    while True:
        seconds_left = (moment - datetime.now()).total_seconds()
        if seconds_left <= 0:
            return
        time.sleep(min(seconds_left, 0.5))


def report_clock_sync():
    """Say in the log whether this machine believes its clock is set from network time."""
    try:
        answer = subprocess.run(
            ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        answer = ""
    if answer == "yes":
        log("This machine reports its clock is synchronized to network time")
    elif answer == "no":
        log("NOTE: this machine reports its clock is NOT synchronized to network time. "
            "Its cues may not line up with the other stations'.")
    else:
        log("NOTE: could not find out whether this machine's clock is synchronized")


def mark_late_start(row, late_seconds):
    """Add "started late" to a sent result, keeping any "released late" already there."""
    if row["result"] == "sent":
        row["result"] = "sent (started late)"
    elif row["result"] == "sent (released late)":
        row["result"] = "sent (started late, released late)"
    log(f"NOTE: this cue started {late_seconds:.1f} seconds late")


# ---------------------------------------------------------------------------
# The sent log
# ---------------------------------------------------------------------------

class SentLog:
    """The station's own record of the run: one CSV row per clip."""

    def __init__(self, path):
        self.path = path
        self.file = open(path, "w", newline="")
        self.writer = csv.DictWriter(self.file, fieldnames=SENT_LOG_COLUMNS)
        self.writer.writeheader()
        self.file.flush()

    def new_row(self, clip):
        """A row for one clip, filled in as far as is known before sending."""
        return {
            "number": clip.number,
            "cue": "" if clip.cue is None else clip.cue,
            "station": clip.station,
            "clip": clip.path,
            "clip_seconds": "" if clip.seconds is None else f"{clip.seconds:.3f}",
            "frames_low": "" if clip.frames_low is None else clip.frames_low,
            "frames_high": "" if clip.frames_high is None else clip.frames_high,
            "frames_sent": "",
            "planned_ptt": "",
            "late_seconds": "",
            "ptt_down": "",
            "ptt_up": "",
            "held_seconds": "",
            "release_seconds": "",
            "result": "",
        }

    def write(self, row):
        """Write the row at once, so the log is complete even if the run is cut short."""
        self.writer.writerow(row)
        self.file.flush()

    def close(self):
        self.file.close()


# ---------------------------------------------------------------------------
# The browser and the Push to Talk button
# ---------------------------------------------------------------------------

def find_chromedriver(path_from_command_line):
    """Return the path to chromedriver, or None to let Selenium look for it."""
    if path_from_command_line:
        return path_from_command_line

    on_path = shutil.which("chromedriver")
    if on_path:
        return on_path

    for place in USUAL_CHROMEDRIVER_PLACES:
        if os.path.exists(place):
            return place

    return None


def open_page(url, headless, animations, chromedriver_path, extra_browser_options):
    """Start the browser and load Interlocutor's web page."""
    options = Options()
    if headless:
        options.add_argument("--headless=new")
    if not animations:
        options.add_argument(REDUCED_MOTION_BROWSER_OPTION)
    for extra_option in extra_browser_options:
        options.add_argument(extra_option)

    # Start the browser in its own session, so that Ctrl+C in this terminal
    # stops this script but leaves the browser alive. The script needs the
    # browser for one more click: the one that releases Push to Talk.
    keep_browser_alive_on_ctrl_c = {"start_new_session": True}

    if chromedriver_path:
        log(f"Using chromedriver at {chromedriver_path}")
        service = Service(chromedriver_path, popen_kw=keep_browser_alive_on_ctrl_c)
    else:
        log("No chromedriver found in the usual places; letting Selenium look for one")
        service = Service(popen_kw=keep_browser_alive_on_ctrl_c)
    driver = webdriver.Chrome(service=service, options=options)

    log(f"Opening {url}")
    try:
        driver.get(url)
    except WebDriverException:
        driver.quit()
        raise RuntimeError(
            f"Could not load {url}. Is Interlocutor running with its web interface at this address?"
        )
    return driver


def page_sees_reduced_motion(driver):
    """Ask the page itself whether it has been told to reduce motion."""
    question = "return window.matchMedia('(prefers-reduced-motion: reduce)').matches;"
    return bool(driver.execute_script(question))


def report_motion_setting(driver, animations):
    """Say in the log whether the page is animating, so each run records it."""
    reduced = page_sees_reduced_motion(driver)
    if animations and not reduced:
        log("Page animations are on (--animations)")
    elif animations and reduced:
        log("NOTE: --animations was given, but this machine asks for reduced motion anyway")
    elif reduced:
        log("Page animations are off (reduced motion). Use --animations to turn them on.")
    else:
        log("NOTE: asked the browser for reduced motion, but the page does not see it. "
            "The page is animating.")


def find_ptt_button(driver):
    return driver.find_element(By.ID, PTT_BUTTON_ID)


def ptt_is_down(driver):
    """The page marks the button aria-pressed="true" while transmitting."""
    return find_ptt_button(driver).get_attribute("aria-pressed") == "true"


def wait_until_connected(driver, seconds=20):
    """The page keeps the button disabled until it has reached Interlocutor."""
    log("Waiting for the page to connect to Interlocutor")
    try:
        WebDriverWait(driver, seconds).until(lambda d: find_ptt_button(d).is_enabled())
    except TimeoutException:
        raise RuntimeError(
            f"The Push to Talk button stayed disabled for {seconds} seconds. "
            "Is Interlocutor running with its web interface at this address?"
        )
    log("Page is connected")


def click_ptt_button(driver):
    """
    Click the button the way a person would.

    If something on the page is covering the button, say so and click it
    through the page's own code instead. A covered button is worth knowing
    about: a person would have been blocked.
    """
    button = find_ptt_button(driver)
    try:
        button.click()
    except ElementClickInterceptedException:
        log("NOTE: something on the page was covering the Push to Talk button")
        driver.execute_script("arguments[0].click();", button)


def set_ptt(driver, want_down, seconds=5):
    """Click Push to Talk and wait until the page shows the wanted state."""
    wanted = "down" if want_down else "up"
    click_ptt_button(driver)
    try:
        WebDriverWait(driver, seconds).until(lambda d: ptt_is_down(d) == want_down)
    except TimeoutException:
        raise RuntimeError(f"Clicked Push to Talk, but the page never showed it {wanted}")
    log(f"Push to Talk is {wanted}")
    return datetime.now()


# ---------------------------------------------------------------------------
# The page's own count of what was sent
# ---------------------------------------------------------------------------

# Marks every line now in the page's Web Interface Log as already seen.
MARK_LOG_LINES_SEEN = """
document.querySelectorAll('#system-log .log-entry').forEach(
    function (entry) { entry.dataset.robotSeen = 'yes'; });
"""

# Returns the text of the first unseen "Outgoing transmission completed" line, or null.
FIND_NEW_COMPLETED_LINE = """
var entries = document.querySelectorAll('#system-log .log-entry');
for (var i = 0; i < entries.length; i++) {
    var entry = entries[i];
    if (!entry.dataset.robotSeen &&
        entry.textContent.indexOf('Outgoing transmission completed') !== -1) {
        return entry.textContent;
    }
}
return null;
"""


def mark_log_lines_seen(driver):
    """Before keying up: remember which log lines are old, so the new one stands out."""
    driver.execute_script(MARK_LOG_LINES_SEEN)


def frames_the_page_counted(driver):
    """
    After keying down: read how many voice frames the page says were sent.

    The page logs "Outgoing transmission completed: STATION (N packets, ...)".
    This is the station's own count, the "sent" in planned, sent, heard.
    Returns the number, or None if the line did not appear in time.
    """
    try:
        line = WebDriverWait(driver, SENT_COUNT_WAIT_SECONDS).until(
            lambda d: d.execute_script(FIND_NEW_COMPLETED_LINE)
        )
    except TimeoutException:
        return None
    found = re.search(r"\((\d+) packets", str(line))
    return int(found.group(1)) if found else None


def record_frames_sent(driver, clip, row):
    """Put the page's count in the sent log, and say so if it is not a planned count."""
    frames_sent = frames_the_page_counted(driver)
    if frames_sent is None:
        log("NOTE: the page did not report a frame count for this transmission")
        return
    row["frames_sent"] = frames_sent
    if clip.frames_low is not None and frames_sent not in (clip.frames_low, clip.frames_high):
        log(f"NOTE: the page counted {frames_sent} frames sent; "
            f"the clip's length allows {clip.frames_low} or {clip.frames_high}")
    else:
        log(f"The page counted {frames_sent} frames sent")


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

def play_clip(clip_path, sink_name, max_seconds):
    """Play one clip into the virtual microphone and wait until it has finished."""
    command = ["paplay", f"--device={sink_name}", clip_path]
    started = time.monotonic()
    subprocess.run(command, check=True, timeout=max_seconds)
    return time.monotonic() - started


def transmit_clip(driver, clip, row, sink_name, max_seconds):
    """
    Key up, play the clip, key down, filling in the clip's sent-log row as it goes.

    Push to Talk is always released, even if playing fails. The row's result
    is only set to "sent" if everything worked; the caller writes the row
    either way.

    Returns True if Push to Talk came up late after the clip finished.
    """
    log(f"Clip: {clip.path}")
    row["result"] = "stopped before Push to Talk went down"
    mark_log_lines_seen(driver)
    went_down = set_ptt(driver, want_down=True)
    row["ptt_down"] = timestamp(went_down)
    row["result"] = "stopped while playing"
    try:
        seconds_played = play_clip(clip.path, sink_name, max_seconds)
        clip_finished = datetime.now()
        log(f"Clip finished after {seconds_played:.1f} seconds")
        row["result"] = "played, but the release was not confirmed"
    finally:
        came_up = set_ptt(driver, want_down=False)
        row["ptt_up"] = timestamp(came_up)
        row["held_seconds"] = f"{(came_up - went_down).total_seconds():.3f}"

    release_seconds = (came_up - clip_finished).total_seconds()
    row["release_seconds"] = f"{release_seconds:.3f}"
    released_late = release_seconds >= LATE_RELEASE_SECONDS
    if released_late:
        log(f"NOTE: Push to Talk came up {release_seconds:.1f} seconds after the clip finished")
        row["result"] = "sent (released late)"
    else:
        row["result"] = "sent"
    record_frames_sent(driver, clip, row)
    return released_late


def describe_run(clips_to_send, gap_seconds):
    """One line saying how much is about to be sent and roughly how long it will take."""
    known_lengths = [clip.seconds for clip in clips_to_send if clip.seconds is not None]
    audio_minutes = sum(known_lengths) / 60
    total_minutes = audio_minutes + gap_seconds * (len(clips_to_send) - 1) / 60
    return (f"{len(clips_to_send)} clip(s), {audio_minutes:.1f} minutes of audio, "
            f"about {total_minutes:.1f} minutes with the gaps")


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Press Push to Talk on Interlocutor's web page and play clips into the virtual microphone."
    )
    parser.add_argument("clips", nargs="*", help="WAV files to send, in order (not used with --cue-sheet)")
    parser.add_argument("--cue-sheet", default=None,
                        help="play this station's part from a cue sheet made by make_cue_sheet.py")
    parser.add_argument("--station", default=None,
                        help="with --cue-sheet: this station's identifier, as written in the sheet")
    parser.add_argument("--start-at", default=None,
                        help="with --cue-sheet: the start time shared by all stations, "
                             "for example 17:45:00")
    parser.add_argument("--clips-dir", default="clips",
                        help="with --cue-sheet: directory holding the clips (default: %(default)s)")
    parser.add_argument("--url", default="http://localhost:8000",
                        help="address of Interlocutor's web page (default: %(default)s)")
    parser.add_argument("--sink", default="robot_mic",
                        help="name of the virtual microphone's sink (default: %(default)s)")
    parser.add_argument("--gap", type=float, default=2.0,
                        help="seconds of quiet between clips (default: %(default)s)")
    parser.add_argument("--min-seconds", type=float, default=0.0,
                        help="skip clips shorter than this (default: send every clip that is not empty)")
    parser.add_argument("--max-seconds", type=float, default=180.0,
                        help="longest time to hold Push to Talk for one clip (default: %(default)s)")
    parser.add_argument("--sent-log", default=None,
                        help="where to write the sent log (default: sent_<date>_<time>.csv in this directory)")
    parser.add_argument("--headless", action="store_true",
                        help="run the browser without a window")
    parser.add_argument("--animations", action="store_true",
                        help="let the page animate (default: ask the page for reduced motion, "
                             "which saves the robot's browser about a processor core on a Raspberry Pi)")
    parser.add_argument("--chromedriver", default=None,
                        help="path to chromedriver, if it is not found automatically")
    parser.add_argument("--browser-option", action="append", default=[],
                        help="extra option to pass to the browser (may be repeated)")
    arguments = parser.parse_args()

    if arguments.cue_sheet:
        if arguments.clips:
            parser.error("give clips on the command line or --cue-sheet, not both")
        if not arguments.station or not arguments.start_at:
            parser.error("--cue-sheet needs --station and --start-at")
        arguments.station = arguments.station.upper()
    elif not arguments.clips:
        parser.error("give clips to send, or --cue-sheet")
    return arguments


def main():
    arguments = parse_arguments()

    if shutil.which("paplay") is None:
        sys.exit("paplay was not found. Install it with: sudo apt install pulseaudio-utils")

    start_time = None
    if arguments.cue_sheet:
        # Playing a part: every cue is sent, at its own time. Nothing is skipped.
        clips = load_station_cues(arguments.cue_sheet, arguments.station, arguments.clips_dir)
        start_time = parse_start_time(arguments.start_at)
        arguments.min_seconds = 0.0
    else:
        clips = [load_clip(number, path) for number, path in enumerate(arguments.clips, start=1)]
    clips_to_send = [clip for clip in clips if reason_to_skip(clip, arguments.min_seconds) is None]
    if not clips_to_send:
        sys.exit("No usable clips to send.")

    sent_log_path = arguments.sent_log or datetime.now().strftime("sent_%Y%m%d_%H%M%S.csv")
    sent_log = SentLog(sent_log_path)
    log(f"Sent log: {sent_log_path}")
    if start_time is None:
        log(describe_run(clips_to_send, arguments.gap))
    else:
        first_cue = clips[0]
        first_click = start_time + timedelta(seconds=first_cue.offset_seconds)
        log(f"Cue sheet {arguments.cue_sheet}: {len(clips)} cue(s) for {arguments.station}")
        log(f"Start time {timestamp(start_time)}; this station's first cue is "
            f"cue {first_cue.cue} at {timestamp(first_click)}")
        report_clock_sync()

    driver = None
    clips_sent = 0
    late_releases = 0
    late_starts = 0
    try:
        driver = open_page(
            arguments.url,
            arguments.headless,
            arguments.animations,
            find_chromedriver(arguments.chromedriver),
            arguments.browser_option,
        )
        wait_until_connected(driver)
        report_motion_setting(driver, arguments.animations)

        if ptt_is_down(driver):
            raise RuntimeError("Push to Talk is already down on this page. Not starting.")

        if start_time is not None:
            seconds_to_start = (start_time - datetime.now()).total_seconds()
            if seconds_to_start > 0:
                log(f"Ready. The start time is in {seconds_to_start:.0f} seconds.")
            else:
                log(f"NOTE: the start time passed {-seconds_to_start:.1f} seconds ago while "
                    "the browser was starting. Cues already due will start late.")

        for clip in clips:
            row = sent_log.new_row(clip)

            skip_reason = reason_to_skip(clip, arguments.min_seconds)
            if skip_reason:
                log(f"Skipping {clip.path}: {skip_reason}")
                row["result"] = f"skipped: {skip_reason}"
                sent_log.write(row)
                continue

            late_seconds = None
            try:
                if start_time is None:
                    if clips_sent > 0:
                        time.sleep(arguments.gap)
                    log(f"--- {clip.number} of {len(clips)} ---")
                else:
                    # Wait for this cue's time on the clock. If it has already
                    # passed, start at once and record how late.
                    planned = start_time + timedelta(seconds=clip.offset_seconds)
                    row["planned_ptt"] = timestamp(planned)
                    row["result"] = "stopped while waiting for its cue time"
                    wait_until(planned)
                    late_seconds = (datetime.now() - planned).total_seconds()
                    row["late_seconds"] = f"{late_seconds:.3f}"
                    log(f"--- cue {clip.cue} ({clip.number} of {len(clips)} for this station) ---")

                if transmit_clip(driver, clip, row, arguments.sink, arguments.max_seconds):
                    late_releases += 1
                clips_sent += 1
                if late_seconds is not None and late_seconds >= LATE_START_SECONDS:
                    mark_late_start(row, late_seconds)
                    late_starts += 1
            finally:
                sent_log.write(row)

        log(f"Done. Sent {clips_sent} clip(s).")
        if late_releases:
            log(f"NOTE: {late_releases} of them had Push to Talk released late; see the sent log.")
        if late_starts:
            log(f"NOTE: {late_starts} of them started late; see the sent log.")

    except KeyboardInterrupt:
        log("Stopped by Ctrl+C")
    except subprocess.TimeoutExpired:
        log(f"STOPPED: a clip ran longer than {arguments.max_seconds} seconds")
    except subprocess.CalledProcessError as error:
        log(f"STOPPED: paplay failed with exit code {error.returncode}")
    except RuntimeError as error:
        log(f"STOPPED: {error}")
    except WebDriverException as error:
        first_line = str(error).strip().splitlines()[0]
        log(f"STOPPED: browser problem: {first_line}")
        if driver is None:
            log("The browser did not start. On a Raspberry Pi the driver usually comes from:")
            log("    sudo apt install chromium-chromedriver    (or: chromium-driver)")
    finally:
        release_and_close(driver)
        sent_log.close()
        log(f"Sent log written to {sent_log_path}")


def release_and_close(driver):
    """Never leave the transmitter keyed, whatever went wrong."""
    if driver is None:
        return
    try:
        if ptt_is_down(driver):
            log("Push to Talk was still down at exit; releasing it")
            set_ptt(driver, want_down=False)
    except Exception as error:
        first_line = str(error).strip().splitlines()[0]
        log(f"WARNING: could not confirm Push to Talk is up: {first_line}")
        log("WARNING: CHECK THE TRANSMITTER. Open Interlocutor's page; if it shows")
        log("WARNING: TRANSMITTING, click the button once to release it.")
    try:
        driver.quit()
    except Exception:
        pass


if __name__ == "__main__":
    main()
