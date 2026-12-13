#!/usr/bin/env python3
"""
observer.py - writes down everything a station heard.

This is the traffic generator's observer. It connects to a running
Interlocutor the same way the web page does, listens to the feed the page
listens to, and writes one row to the heard log for every voice transmission
and every chat message the station receives.

It only listens. It sends nothing to Interlocutor and nothing over the air.
A station can run an observer whether or not it ever transmits.

The heard log is a CSV file. Compare it afterwards with the sent logs written
by robot_ptt.py on the sending stations.

Run it in the same Python environment as Interlocutor (it needs the
"websockets" package, which Interlocutor already installs):

    python3 observer.py
    python3 observer.py --url ws://localhost:8010/ws --heard-log run1_heard.csv

How a voice transmission is recorded:

    - It starts at the sender's start message (PTT_START). If voice arrives
      with no start message, it starts at the first voice frame and the row
      says so. Over the air, a start message can be lost.
    - It ends at the sender's stop message (PTT_STOP). If voice stops for
      --silence-seconds with no stop message, it ends there and the row says
      so. Over the air, a stop message can be lost, or the signal can fade.
    - Frames are counted one per voice frame reported by Interlocutor.
      Each frame is 40 milliseconds.
    - The longest wait between two frames is recorded, with the frame it came
      after. A wait near 0.08 seconds means one frame is missing there.

Stop it with Ctrl+C. Rows are written as each transmission ends, so the log
is complete up to that moment.
"""

import argparse
import csv
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

try:
    from websockets.exceptions import ConnectionClosed, InvalidHandshake
    from websockets.sync.client import connect
except ImportError:
    sys.exit("The 'websockets' package was not found. Run this in the same Python "
             "environment as Interlocutor, or install it with: pip install websockets")


# Opulent Voice sends one voice frame every 40 milliseconds.
SECONDS_PER_FRAME = 0.040

# How often to look for transmissions that have gone quiet.
CHECK_SECONDS = 0.25

HEARD_LOG_COLUMNS = [
    "number",           # position in this log, counting from 1
    "kind",             # voice or text
    "station",          # who it was from
    "started",          # when the start message arrived (or the first voice frame)
    "first_audio",      # when the first voice frame arrived
    "last_audio",       # when the last voice frame arrived
    "ended",            # when the stop message arrived; empty if there was none
    "frames",           # voice frames heard
    "seconds",          # frames times 40 milliseconds
    "longest_gap_seconds",      # longest wait between two voice frames; normally about 0.04
    "longest_gap_after_frame",  # which frame that wait came after, counting from 1
    "started_by",       # start message, or first audio
    "ended_by",         # stop message, silence, new start message, or observer stopped
    "transmission_id",  # Interlocutor's own name for the transmission, when it gave one
    "text",             # the chat message, for text rows
]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def log(message):
    """Print one line with the time, so runs can be compared afterwards."""
    now = datetime.now().strftime("%H:%M:%S.%f")[:-3]
    print(f"[{now}] {message}", flush=True)


def timestamp(moment):
    """A date and time to the millisecond, for the heard log. Empty if there is none."""
    if moment is None:
        return ""
    return moment.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


# ---------------------------------------------------------------------------
# The heard log
# ---------------------------------------------------------------------------

class HeardLog:
    """The station's own record of what it heard: one CSV row per item."""

    def __init__(self, path):
        self.path = path
        self.file = open(path, "w", newline="")
        self.writer = csv.DictWriter(self.file, fieldnames=HEARD_LOG_COLUMNS)
        self.writer.writeheader()
        self.file.flush()
        self.rows_written = 0

    def write(self, row):
        """Number the row and write it at once, so nothing is lost if the run is cut short."""
        self.rows_written += 1
        complete_row = {name: "" for name in HEARD_LOG_COLUMNS}
        complete_row.update(row)
        complete_row["number"] = self.rows_written
        self.writer.writerow(complete_row)
        self.file.flush()

    def close(self):
        self.file.close()


# ---------------------------------------------------------------------------
# Voice transmissions
# ---------------------------------------------------------------------------

@dataclass
class Transmission:
    """One voice transmission that is still in progress."""
    station: str
    started: datetime
    started_by: str                         # "start message" or "first audio"
    first_audio: Optional[datetime] = None
    last_audio: Optional[datetime] = None
    frames: int = 0
    transmission_id: str = ""

    # The longest wait between one voice frame and the next. Frames normally
    # arrive 40 milliseconds apart, so a wait near 80 milliseconds means one
    # frame is missing at that point, and a longer wait means a pause or a fade.
    longest_gap_seconds: float = 0.0
    longest_gap_after_frame: int = 0

    def last_activity(self):
        """When this transmission last showed signs of life."""
        return self.last_audio or self.started


class Listener:
    """
    Follows the feed and keeps track of who is transmitting.

    More than one station can be transmitting at once, so open transmissions
    are kept per station.
    """

    def __init__(self, heard_log, silence_seconds):
        self.heard_log = heard_log
        self.silence_seconds = silence_seconds
        self.open_transmissions = {}        # station -> Transmission
        self.voice_rows = 0
        self.text_rows = 0

    # -- what the feed can tell us ------------------------------------------

    def handle(self, message, now):
        """Act on one message from Interlocutor's feed."""
        kind = message.get("type")
        data = message.get("data") or {}

        if kind == "control_received":
            self.control_received(data, now)
        elif kind == "audio_received":
            self.voice_frame_received(data, now)
        elif kind == "transmission_ended":
            self.transmission_id_received(data)
        elif kind == "message_received":
            self.text_received(data, now)
        # Everything else on the feed (status, configuration, the station's
        # own outgoing transmissions) is not something the station heard.

    def control_received(self, data, now):
        station = data.get("from", "UNKNOWN")
        content = data.get("content", "")
        if content == "PTT_START":
            self.start_message(station, now)
        elif content == "PTT_STOP":
            self.stop_message(station, now)

    def start_message(self, station, now):
        if station in self.open_transmissions:
            # The previous transmission never got a stop message.
            self.close(station, ended=None, ended_by="new start message")
        self.open_transmissions[station] = Transmission(station, started=now, started_by="start message")

    def voice_frame_received(self, data, now):
        station = data.get("from_station", "UNKNOWN")
        transmission = self.open_transmissions.get(station)
        if transmission is None:
            # Voice with no start message: the start was lost, or the
            # transmission was closed for silence and the voice came back.
            transmission = Transmission(station, started=now, started_by="first audio")
            self.open_transmissions[station] = transmission
        if transmission.first_audio is None:
            transmission.first_audio = now
        else:
            gap_seconds = (now - transmission.last_audio).total_seconds()
            if gap_seconds > transmission.longest_gap_seconds:
                transmission.longest_gap_seconds = gap_seconds
                transmission.longest_gap_after_frame = transmission.frames
        transmission.last_audio = now
        transmission.frames += 1

    def transmission_id_received(self, data):
        """Interlocutor names the transmission just before it passes on the stop message."""
        station = data.get("station_id", "UNKNOWN")
        transmission = self.open_transmissions.get(station)
        if transmission is not None:
            transmission.transmission_id = data.get("transmission_id") or ""

    def stop_message(self, station, now):
        if station in self.open_transmissions:
            self.close(station, ended=now, ended_by="stop message")
        else:
            log(f"NOTE: stop message from {station} with no transmission open "
                "(already closed for silence, or its start and voice were never heard)")

    def text_received(self, data, now):
        station = data.get("from", "UNKNOWN")
        text = data.get("content", "")
        self.heard_log.write({
            "kind": "text",
            "station": station,
            "started": timestamp(now),
            "text": text,
        })
        self.text_rows += 1
        log(f"text  {station}: {text[:60]}")

    # -- closing --------------------------------------------------------------

    def close_quiet_transmissions(self, now):
        """End any transmission whose voice stopped without a stop message."""
        for station, transmission in list(self.open_transmissions.items()):
            quiet_for = (now - transmission.last_activity()).total_seconds()
            if quiet_for >= self.silence_seconds:
                self.close(station, ended=None, ended_by="silence")

    def close_everything(self, reason):
        for station in list(self.open_transmissions):
            self.close(station, ended=None, ended_by=reason)

    def close(self, station, ended, ended_by):
        """Write the transmission's row and forget it."""
        transmission = self.open_transmissions.pop(station)
        seconds = transmission.frames * SECONDS_PER_FRAME
        self.heard_log.write({
            "kind": "voice",
            "station": transmission.station,
            "started": timestamp(transmission.started),
            "first_audio": timestamp(transmission.first_audio),
            "last_audio": timestamp(transmission.last_audio),
            "ended": timestamp(ended),
            "frames": transmission.frames,
            "seconds": f"{seconds:.2f}",
            "longest_gap_seconds": f"{transmission.longest_gap_seconds:.3f}" if transmission.frames > 1 else "",
            "longest_gap_after_frame": transmission.longest_gap_after_frame if transmission.frames > 1 else "",
            "started_by": transmission.started_by,
            "ended_by": ended_by,
            "transmission_id": transmission.transmission_id,
        })
        self.voice_rows += 1
        unusual = ""
        if transmission.started_by != "start message" or ended_by != "stop message":
            unusual = f"  ({transmission.started_by}, {ended_by})"
        log(f"voice {station}: {transmission.frames} frames, {seconds:.1f} seconds{unusual}")


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------

def listen(url, listener):
    """Connect to Interlocutor's feed and follow it until it closes or the observer is stopped."""
    log(f"Connecting to {url}")
    connected = False
    try:
        # No size limit: the feed sometimes carries whole recordings to the page.
        with connect(url, max_size=None) as feed:
            connected = True
            log("Connected. Listening. Stop with Ctrl+C.")
            follow(feed, listener)
    except (OSError, InvalidHandshake) as error:
        if connected:
            raise RuntimeError(f"Lost the connection to {url} ({error}).")
        raise RuntimeError(
            f"Could not connect to {url} ({error}). "
            "Is Interlocutor running with its web interface at this address?"
        )


def follow(feed, listener):
    """Read the feed one message at a time, checking for silence in between."""
    while True:
        try:
            text = feed.recv(timeout=CHECK_SECONDS)
        except TimeoutError:
            text = None             # nothing arrived; just check for silence

        now = datetime.now()
        if text is not None:
            try:
                message = json.loads(text)
            except (TypeError, ValueError):
                message = None      # not something we understand; ignore it
            if isinstance(message, dict):
                listener.handle(message, now)
        listener.close_quiet_transmissions(now)


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Write down every voice transmission and chat message a station hears."
    )
    parser.add_argument("--url", default="ws://localhost:8000/ws",
                        help="address of Interlocutor's feed (default: %(default)s)")
    parser.add_argument("--heard-log", default=None,
                        help="where to write the heard log (default: heard_<date>_<time>.csv in this directory)")
    parser.add_argument("--silence-seconds", type=float, default=3.0,
                        help="end a transmission after this long without voice and without "
                             "a stop message (default: %(default)s)")
    return parser.parse_args()


def main():
    arguments = parse_arguments()

    heard_log_path = arguments.heard_log or datetime.now().strftime("heard_%Y%m%d_%H%M%S.csv")
    heard_log = HeardLog(heard_log_path)
    log(f"Heard log: {heard_log_path}")
    listener = Listener(heard_log, arguments.silence_seconds)

    reason_for_stopping = "observer stopped"
    try:
        listen(arguments.url, listener)
    except KeyboardInterrupt:
        log("Stopped by Ctrl+C")
    except ConnectionClosed:
        log("STOPPED: Interlocutor closed the connection")
        reason_for_stopping = "connection closed"
    except RuntimeError as error:
        log(f"STOPPED: {error}")
    finally:
        listener.close_everything(reason_for_stopping)
        heard_log.close()
        log(f"Heard {listener.voice_rows} voice transmission(s) and {listener.text_rows} text message(s).")
        log(f"Heard log written to {heard_log_path}")


if __name__ == "__main__":
    main()
