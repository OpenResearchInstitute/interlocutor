#!/usr/bin/env python3
"""
check_station.py - check that a station is ready to take part in a run.

Run it on the station, before a run. It looks; it changes nothing.

    python3 check_station.py --station W6ORI-CDR
    python3 check_station.py --station W6ORI-CDR --url http://localhost:8010 \\
        --clips-dir ~/clips --cue-sheet rehearsal.csv

It checks:

    - the virtual microphone is the default sound input, the default output
      is not the virtual microphone, and a program is recording from it
    - the tools the robot needs are installed
    - this machine says its clock is synchronized to network time
    - Interlocutor is running, its station identifier is the one given, and
      Push to Talk is up
    - with --clips-dir: the clips are there, and a fingerprint of all of them,
      to compare with the other stations (the fingerprints must be the same)
    - with --cue-sheet as well: this station's clips match the cue sheet

Each line says OK, NOTE or PROBLEM. It exits with status 1 if there is any
PROBLEM. A station that only listens can ignore the sound and clip lines.
"""

import argparse
import csv
import glob
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

VIRTUAL_MICROPHONE_SINK = "robot_mic"
VIRTUAL_MICROPHONE_SOURCE = VIRTUAL_MICROPHONE_SINK + ".monitor"

# Where Raspberry Pi OS and Debian usually put the browser driver.
USUAL_CHROMEDRIVER_PLACES = [
    "/usr/bin/chromedriver",
    "/usr/lib/chromium-browser/chromedriver",
    "/usr/lib/chromium/chromedriver",
]

# A clip's length must match the cue sheet this closely. The sheet rounds to milliseconds.
CLIP_LENGTH_TOLERANCE_SECONDS = 0.002


class Report:
    """Prints one line per check and remembers whether anything was wrong."""

    def __init__(self):
        self.problems = 0

    def ok(self, message):
        print(f"OK       {message}")

    def note(self, message):
        print(f"NOTE     {message}")

    def problem(self, message):
        print(f"PROBLEM  {message}")
        self.problems += 1


def run_command(command):
    """Run a command and return what it printed, or None if it could not be run."""
    try:
        answer = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if answer.returncode != 0:
        return None
    return answer.stdout


# ---------------------------------------------------------------------------
# Sound
# ---------------------------------------------------------------------------

def sound_defaults():
    """Return (server name, default source, default sink) from the sound service, or None."""
    output = run_command(["pactl", "info"])
    if output is None:
        return None
    values = {}
    for line in output.splitlines():
        if ":" in line:
            name, value = line.split(":", 1)
            values[name.strip()] = value.strip()
    return (values.get("Server Name", "unknown"),
            values.get("Default Source", ""),
            values.get("Default Sink", ""))


def programs_recording_from_virtual_microphone():
    """How many recording streams are attached to the virtual microphone, or None if unknown."""
    sources = run_command(["pactl", "list", "short", "sources"])
    recordings = run_command(["pactl", "list", "short", "source-outputs"])
    if sources is None or recordings is None:
        return None

    source_number = None
    for line in sources.splitlines():
        fields = line.split("\t")
        if len(fields) >= 2 and fields[1] == VIRTUAL_MICROPHONE_SOURCE:
            source_number = fields[0]
    if source_number is None:
        return None

    attached = 0
    for line in recordings.splitlines():
        fields = line.split("\t")
        if len(fields) >= 2 and fields[1] == source_number:
            attached += 1
    return attached


def check_sound(report):
    if shutil.which("pactl") is None:
        report.problem("pactl was not found, so the sound setup cannot be checked")
        return
    defaults = sound_defaults()
    if defaults is None:
        report.problem("the sound service did not answer. Is this the logged-in desktop user?")
        return
    server, source, sink = defaults
    report.ok(f"sound service: {server}")

    if source == VIRTUAL_MICROPHONE_SOURCE:
        report.ok(f"default input is the virtual microphone ({source})")
    else:
        report.problem(f"default input is {source or 'unknown'}, not {VIRTUAL_MICROPHONE_SOURCE}. "
                       "Clips would not reach Interlocutor.")

    if sink == VIRTUAL_MICROPHONE_SINK:
        report.problem("default output is the virtual microphone. "
                       "Received audio would loop back into the transmitter.")
    else:
        report.ok(f"default output is {sink or 'unknown'}")

    attached = programs_recording_from_virtual_microphone()
    if attached is None:
        report.problem(f"no source named {VIRTUAL_MICROPHONE_SOURCE} was found")
    elif attached == 0:
        report.problem("nothing is recording from the virtual microphone. Is Interlocutor "
                       "running with its audio input set to \"pulse\"?")
    else:
        report.ok(f"{attached} program(s) recording from the virtual microphone")


# ---------------------------------------------------------------------------
# Tools and clock
# ---------------------------------------------------------------------------

def check_tools(report):
    if shutil.which("paplay"):
        report.ok("paplay is installed")
    else:
        report.problem("paplay was not found. Install it with: sudo apt install pulseaudio-utils")

    if importlib.util.find_spec("selenium"):
        report.ok("selenium is installed in this Python environment")
    else:
        report.problem("selenium is not installed in this Python environment (pip install selenium)")

    driver = shutil.which("chromedriver")
    if not driver:
        for place in USUAL_CHROMEDRIVER_PLACES:
            if os.path.exists(place):
                driver = place
    if driver:
        report.ok(f"browser driver: {driver}")
    else:
        report.note("no chromedriver found. Selenium will try to fetch one, which needs "
                    "an internet connection. On a Raspberry Pi: sudo apt install chromium-chromedriver")

    if importlib.util.find_spec("websockets"):
        report.ok("websockets is installed (needed by observer.py and by this check)")
    else:
        report.problem("websockets is not installed in this Python environment. "
                       "Run this in the same environment as Interlocutor.")


def check_clock(report):
    answer = run_command(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if answer is None:
        report.note("could not find out whether the clock is synchronized to network time")
    elif answer.strip() == "yes":
        report.ok("clock is synchronized to network time")
    else:
        report.problem("clock is NOT synchronized to network time. "
                       "Cues would not line up with the other stations'.")


# ---------------------------------------------------------------------------
# Interlocutor
# ---------------------------------------------------------------------------

def feed_address(page_url):
    """The address of Interlocutor's feed, from the address of its web page."""
    return page_url.rstrip("/").replace("http://", "ws://").replace("https://", "wss://") + "/ws"


def check_interlocutor(report, page_url, station):
    try:
        with urllib.request.urlopen(page_url, timeout=5) as page:
            page.read(1)
        report.ok(f"Interlocutor's web page answers at {page_url}")
    except (urllib.error.URLError, OSError) as error:
        report.problem(f"no web page at {page_url} ({error}). Is Interlocutor running "
                       "with its web interface, on this port?")
        return

    try:
        from websockets.sync.client import connect
    except ImportError:
        report.note("could not ask Interlocutor for its station identifier (websockets is missing)")
        return

    # The first thing Interlocutor sends a newly connected page is its status.
    try:
        with connect(feed_address(page_url), max_size=None) as feed:
            first_message = json.loads(feed.recv(timeout=5))
    except Exception as error:
        report.problem(f"could not read Interlocutor's status from its feed ({error})")
        return

    status = first_message.get("data") or {}
    running_as = str(status.get("station_id", ""))
    if not station:
        report.note(f"Interlocutor's station identifier is {running_as} (no --station given to compare)")
    elif running_as.upper() == station.upper():
        report.ok(f"Interlocutor's station identifier is {running_as}")
    else:
        report.problem(f"Interlocutor's station identifier is {running_as}, not {station}")

    if status.get("ptt_active"):
        report.problem("Push to Talk is DOWN on this station right now")
    else:
        report.ok("Push to Talk is up")

    target = status.get("config") or {}
    report.note(f"Interlocutor is sending to {target.get('target_ip')} port {target.get('target_port')}. "
                "Check the target type in the configuration file itself.")


# ---------------------------------------------------------------------------
# Clips
# ---------------------------------------------------------------------------

def check_clips(report, clips_dir, cue_sheet, station):
    clips_dir = os.path.expanduser(clips_dir)
    clip_paths = sorted(glob.glob(os.path.join(clips_dir, "*.wav")))
    if not clip_paths:
        report.problem(f"no .wav files in {clips_dir}")
        return

    # One fingerprint for the whole set: every file's name and contents, in order.
    fingerprint = hashlib.sha256()
    for path in clip_paths:
        fingerprint.update(os.path.basename(path).encode())
        with open(path, "rb") as clip:
            for block in iter(lambda: clip.read(1024 * 1024), b""):
                fingerprint.update(block)
    report.ok(f"{len(clip_paths)} clips in {clips_dir}")
    report.note(f"clips fingerprint: {fingerprint.hexdigest()[:16]}  "
                "(must be the same on every station)")

    if not cue_sheet:
        return
    if not station:
        report.note("give --station as well to check this station's clips against the cue sheet")
        return

    # Read lengths the same way the sheet maker and the robot do.
    from make_cue_sheet import clip_length_seconds

    with open(cue_sheet, newline="") as sheet:
        cues = list(csv.DictReader(line for line in sheet if not line.startswith("#")))
    own_cues = [cue for cue in cues if cue["station"].upper() == station.upper()]
    if not own_cues:
        stations_in_sheet = sorted({cue["station"] for cue in cues})
        report.problem(f"the cue sheet has no cues for {station}. "
                       f"Its stations are: {' '.join(stations_in_sheet)}")
        return

    mismatches = 0
    for cue in own_cues:
        path = os.path.join(clips_dir, cue["item"])
        if not os.path.isfile(path):
            report.problem(f"cue {cue['cue']}: no such file: {path}")
            mismatches += 1
            continue
        length_here = clip_length_seconds(path)
        length_in_sheet = float(cue["length_seconds"])
        if abs(length_here - length_in_sheet) > CLIP_LENGTH_TOLERANCE_SECONDS:
            report.problem(f"cue {cue['cue']}: {cue['item']} is {length_here:.3f} seconds here, "
                           f"but {length_in_sheet:.3f} in the cue sheet")
            mismatches += 1
    if mismatches == 0:
        report.ok(f"all {len(own_cues)} of this station's cues have clips that match the cue sheet")


def main():
    parser = argparse.ArgumentParser(
        description="Check that a station is ready to take part in a traffic generator run."
    )
    parser.add_argument("--station", default=None,
                        help="the station identifier this station should be using")
    parser.add_argument("--url", default="http://localhost:8000",
                        help="address of Interlocutor's web page (default: %(default)s)")
    parser.add_argument("--clips-dir", default=None,
                        help="directory holding the clips; also prints their fingerprint")
    parser.add_argument("--cue-sheet", default=None,
                        help="with --clips-dir and --station: check this station's clips against the sheet")
    arguments = parser.parse_args()

    report = Report()
    check_sound(report)
    check_tools(report)
    check_clock(report)
    check_interlocutor(report, arguments.url, arguments.station)
    if arguments.clips_dir:
        check_clips(report, arguments.clips_dir, arguments.cue_sheet, arguments.station)

    print()
    if report.problems:
        print(f"{report.problems} problem(s). This station is not ready to transmit by robot.")
        sys.exit(1)
    print("No problems found.")


if __name__ == "__main__":
    main()
