#!/usr/bin/env python3
"""
make_cue_sheet.py - make a cue sheet for the Opulent Voice traffic generator.

A cue sheet is the schedule for a run: every cue, the station that plays it,
and when it starts, as an offset in seconds from a start time that is chosen
later, at launch. One sheet is copied to every station. Each station plays
only the rows that carry its own station identifier.

    scene (clips in order) + cast (stations) + pacing (gap, doubling, seed)
        = cue sheet

The same clips, stations, pacing settings, and seed always give the same
sheet. Nothing in the sheet depends on the date or the machine.

Stations are deaf to the channel: they follow the sheet and the clock. So the
sheet itself has to take turns the way operators would, and any doubling
(one station cutting in on the tail of another) is planned here, on purpose.

Example, two stations taking turns with no doubling:

    python3 make_cue_sheet.py clips/clip_04?.wav clips/clip_050.wav \\
        --stations W6ORI-CDR W5NYV-LMP --gap 2 --output rehearsal1.csv

Needs only the Python standard library.
"""

import argparse
import csv
import os
import random
import struct
import sys
from pathlib import Path

SHEET_FORMAT_VERSION = 1

# Opulent Voice station identifiers: at most nine characters from this set.
STATION_ID_MAX_LENGTH = 9
STATION_ID_ALPHABET = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-/.")

COLUMNS = [
    "cue",                      # cue number, starting at 1
    "offset_seconds",           # when push-to-talk is clicked, from the start time
    "station",                  # station identifier that plays this cue
    "kind",                     # "voice" for now; chat, file, telemetry later
    "item",                     # clip file name (no directory)
    "length_seconds",           # clip length, so a station can check its copy
    "doubles_cue",              # cue number this one cuts in on, or blank
    "planned_overlap_seconds",  # how much of that cue's tail is talked over
]


def clip_length_seconds(path):
    """
    Length of a WAV file's audio in seconds, read from its header.

    This is the same reading robot_ptt.py does (its wav_seconds), so the sheet
    and the robot agree on every clip's length. It reads the header directly
    because Python's own wave module (before Python 3.12) refuses the 24-bit
    files that sox writes.
    """
    with open(path, "rb") as wav_file:
        riff_tag, _, wave_tag = struct.unpack("<4sI4s", wav_file.read(12))
        if riff_tag != b"RIFF" or wave_tag != b"WAVE":
            raise ValueError(f"{path} is not a WAV file")

        bytes_per_second = None
        while True:
            chunk_header = wav_file.read(8)
            if len(chunk_header) < 8:
                raise ValueError(f"{path} has no audio data")
            chunk_name, chunk_size = struct.unpack("<4sI", chunk_header)
            padded_size = chunk_size + (chunk_size % 2)   # chunks are padded to an even length

            if chunk_name == b"fmt ":
                format_chunk = wav_file.read(padded_size)
                bytes_per_second = struct.unpack("<I", format_chunk[8:12])[0]
            elif chunk_name == b"data":
                if not bytes_per_second:
                    raise ValueError(f"{path} has audio data before its format")
                bytes_left_in_file = os.path.getsize(path) - wav_file.tell()
                audio_bytes = min(chunk_size, bytes_left_in_file)
                return audio_bytes / bytes_per_second
            else:
                wav_file.seek(padded_size, os.SEEK_CUR)


def check_station_id(station):
    """Stop with a clear message if a station identifier cannot be encoded."""
    if len(station) > STATION_ID_MAX_LENGTH:
        sys.exit(
            f"Station identifier {station!r} is {len(station)} characters; "
            f"the limit is {STATION_ID_MAX_LENGTH}."
        )
    bad = sorted(set(station) - STATION_ID_ALPHABET)
    if bad:
        sys.exit(
            f"Station identifier {station!r} has characters that cannot be "
            f"encoded: {' '.join(bad)}. Allowed: A-Z, 0-9, hyphen, slash, period."
        )


def make_cues(clips, stations, pacing, seed):
    """
    Lay the clips out in time.

    clips    list of (file name, length in seconds), in scene order
    stations list of station identifiers; clips are handed out by rotation
    pacing   the argparse namespace with the pacing settings
    seed     seed for the random choices

    Returns a list of dictionaries, one per cue, keyed by COLUMNS.
    """
    chooser = random.Random(seed)
    cues = []

    # A cue occupies the channel from its click until its audio has ended and
    # the turnaround allowance has passed. The allowance covers the fraction
    # of a second the page takes to confirm push-to-talk down and up.
    channel_free_at = 0.0
    station_free_at = {station: 0.0 for station in stations}
    previous = None   # the cue before this one: (number, offset, length)

    for index, (name, length) in enumerate(clips):
        station = stations[index % len(stations)]

        # Draw all three random numbers for every cue, used or not. Then
        # changing one pacing setting leaves the other choices unchanged.
        doubling_roll = chooser.random()
        overlap_wanted = chooser.uniform(pacing.overlap_min, pacing.overlap_max)
        gap = chooser.uniform(pacing.gap, pacing.gap_max)

        doubles_cue = ""
        planned_overlap = ""

        if previous is None:
            offset = 0.0
        else:
            previous_number, previous_offset, previous_length = previous
            offset = channel_free_at + gap   # the ordinary case: take turns

            if doubling_roll < pacing.doubling:
                # Cut in on the tail of the previous cue, but never talk over
                # more than half of it.
                overlap = min(overlap_wanted, previous_length / 2)
                cut_in_at = previous_offset + previous_length - overlap
                # A station cannot cut in while it is still busy itself.
                if cut_in_at >= station_free_at[station]:
                    offset = cut_in_at
                    doubles_cue = previous_number
                    planned_overlap = f"{overlap:.3f}"

        busy_until = offset + length + pacing.turnaround
        channel_free_at = max(channel_free_at, busy_until)
        station_free_at[station] = busy_until
        previous = (index + 1, offset, length)

        cues.append(
            {
                "cue": index + 1,
                "offset_seconds": f"{offset:.3f}",
                "station": station,
                "kind": "voice",
                "item": name,
                "length_seconds": f"{length:.3f}",
                "doubles_cue": doubles_cue,
                "planned_overlap_seconds": planned_overlap,
            }
        )

    return cues


def write_sheet(path, cues, stations, pacing, seed, skipped):
    """Write the sheet: settings as '#' lines, then one CSV row per cue."""
    settings = [
        ("format_version", SHEET_FORMAT_VERSION),
        ("stations", " ".join(stations)),
        ("casting", "rotation"),
        ("gap_seconds", pacing.gap),
        ("gap_max_seconds", pacing.gap_max),
        ("turnaround_seconds", pacing.turnaround),
        ("doubling_probability", pacing.doubling),
        ("overlap_min_seconds", pacing.overlap_min),
        ("overlap_max_seconds", pacing.overlap_max),
        ("min_clip_seconds", pacing.min_length),
        ("seed", seed),
        ("skipped_clips", " ".join(skipped) if skipped else "none"),
    ]
    with open(path, "w", newline="") as sheet:
        sheet.write("# Cue sheet for the Opulent Voice traffic generator\n")
        sheet.write("# Offsets are seconds from a start time given at launch.\n")
        for name, value in settings:
            sheet.write(f"# {name}: {value}\n")
        writer = csv.DictWriter(sheet, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(cues)


def print_summary(cues, stations):
    """Say what the sheet contains, so it can be checked by eye."""
    last = cues[-1]
    end = max(float(c["offset_seconds"]) + float(c["length_seconds"]) for c in cues)
    doubled = sum(1 for c in cues if c["doubles_cue"] != "")
    print(f"{len(cues)} cues, {doubled} of them doublings.")
    print(f"Last cue starts at {float(last['offset_seconds']):.1f} seconds; "
          f"the audio ends about {end:.1f} seconds after the start time.")
    for station in stations:
        own = [c for c in cues if c["station"] == station]
        talk = sum(float(c["length_seconds"]) for c in own)
        print(f"  {station}: {len(own)} cues, {talk:.1f} seconds of audio")


def main():
    parser = argparse.ArgumentParser(
        description="Make a cue sheet for the Opulent Voice traffic generator."
    )
    parser.add_argument("clips", nargs="+", type=Path,
                        help="clip files, in the order they are to be heard")
    parser.add_argument("--stations", nargs="+", required=True,
                        help="station identifiers, in rotation order")
    parser.add_argument("--output", type=Path, default=Path("cue_sheet.csv"),
                        help="file to write (default: cue_sheet.csv)")
    parser.add_argument("--gap", type=float, default=2.0,
                        help="pause after each cue, in seconds (default: 2)")
    parser.add_argument("--gap-max", type=float, default=None,
                        help="if given, each pause is random between --gap and this")
    parser.add_argument("--turnaround", type=float, default=1.0,
                        help="allowance for pressing and releasing push-to-talk, "
                             "in seconds (default: 1)")
    parser.add_argument("--doubling", type=float, default=0.0,
                        help="chance, 0 to 1, that a cue cuts in on the one "
                             "before it (default: 0)")
    parser.add_argument("--overlap-min", type=float, default=0.5,
                        help="shortest planned cut-in, in seconds (default: 0.5)")
    parser.add_argument("--overlap-max", type=float, default=3.0,
                        help="longest planned cut-in, in seconds (default: 3)")
    parser.add_argument("--min-length", type=float, default=0.2,
                        help="leave out clips shorter than this (default: 0.2)")
    parser.add_argument("--seed", type=int, default=1,
                        help="seed for the random choices (default: 1)")
    pacing = parser.parse_args()

    if pacing.gap_max is None:
        pacing.gap_max = pacing.gap
    if pacing.gap_max < pacing.gap:
        sys.exit("--gap-max must not be smaller than --gap.")
    if not 0.0 <= pacing.doubling <= 1.0:
        sys.exit("--doubling is a probability, from 0 to 1.")
    if pacing.overlap_max < pacing.overlap_min:
        sys.exit("--overlap-max must not be smaller than --overlap-min.")

    stations = [station.upper() for station in pacing.stations]
    for station in stations:
        check_station_id(station)
    if len(set(stations)) != len(stations):
        sys.exit("Each station identifier may appear only once.")

    clips = []
    skipped = []
    for path in pacing.clips:
        try:
            length = clip_length_seconds(path)
        except (OSError, ValueError, struct.error) as error:
            sys.exit(f"Could not read {path}: {error}")
        if length < pacing.min_length:
            skipped.append(path.name)
        else:
            clips.append((path.name, length))
    if not clips:
        sys.exit("No clips long enough to schedule.")

    cues = make_cues(clips, stations, pacing, pacing.seed)
    write_sheet(pacing.output, cues, stations, pacing, pacing.seed, skipped)

    print(f"Wrote {pacing.output}")
    if skipped:
        print(f"Left out {len(skipped)} short clips: {' '.join(skipped)}")
    print_summary(cues, stations)


if __name__ == "__main__":
    main()
