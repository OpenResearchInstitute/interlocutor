#!/usr/bin/env python3
"""
score_run.py - compare what every station sent with what every other station heard.

After a run, each transmitting station has a sent log (from robot_ptt.py) and
each station has a heard log (from observer.py). This script lines them up:
for every transmission, and for every other station, how many voice frames
were sent and how many were heard.

    python3 score_run.py \\
        --sent  run1_sent_cdr.csv run1_sent_lmp.csv \\
        --heard W6ORI-CDR=run1_heard_cdr.csv W5NYV-LMP=run1_heard_lmp.csv \\
        --output run1_results.csv

A heard log does not say which station it was recorded on, so each one is
given as STATION=FILE. A sent log made from a cue sheet names its own station;
a sent log made from clips on the command line does not, and is also given as
STATION=FILE.

How transmissions are matched: a heard row belongs to a sent row when it is
from that sender and it started between that row's Push to Talk down and up
times (with a margin for clock differences). If a transmission was heard in
several pieces, for example after a fade, the pieces are added together.

It writes one row per transmission per listening station to the results file,
and prints a summary. It changes nothing and needs only the Python standard
library.

The test for loss is "heard equals sent". The sent count is the one the
sending station's own page reported. See the README for the scoring rule.
"""

import argparse
import csv
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import List, Optional

TIME_FORMAT = "%Y-%m-%d %H:%M:%S.%f"

RESULT_COLUMNS = [
    "cue",                        # cue number, or blank if the run had no cue sheet
    "sender",
    "listener",
    "clip",
    "frames_low",                 # the two frame counts the clip's length allows
    "frames_high",
    "frames_sent",                # the sender's own page count; blank if not recorded
    "frames_heard",               # voice frames this listener heard, all pieces together
    "difference",                 # sent minus heard; blank if the sent count is unknown
    "pieces",                     # how many separate transmissions the listener logged for it
    "started_by",                 # from the heard log: start message, or first audio
    "ended_by",                   # from the heard log: stop message, silence, ...
    "longest_gap_seconds",        # longest wait between two frames, where the heard log has it
    "listener_was_transmitting",  # yes if the listener's own Push to Talk was down during it
    "others_transmitting",        # other stations whose Push to Talk was down during it
    "verdict",
]


# ---------------------------------------------------------------------------
# Reading the logs
# ---------------------------------------------------------------------------

def parse_time(text):
    """A time from a log, or None if the cell is empty."""
    if not text:
        return None
    return datetime.strptime(text, TIME_FORMAT)


def parse_int(text):
    """A whole number from a log, or None if the cell is empty."""
    if text is None or text == "":
        return None
    return int(text)


def split_station_and_file(argument):
    """Split STATION=FILE. Returns (None, argument) if there is no station."""
    if "=" in argument:
        station, path = argument.split("=", 1)
        return station.upper(), path
    return None, argument


@dataclass
class SentRow:
    """One transmission, as the sending station recorded it."""
    sender: str
    cue: Optional[int]
    clip: str
    frames_low: Optional[int]
    frames_high: Optional[int]
    frames_sent: Optional[int]
    ptt_down: Optional[datetime]
    ptt_up: Optional[datetime]
    result: str


@dataclass
class HeardRow:
    """One voice transmission, as a listening station recorded it."""
    listener: str
    sender: str
    started: datetime
    frames: int
    started_by: str
    ended_by: str
    longest_gap_seconds: Optional[float]
    matched: bool = False


def read_sent_log(argument):
    station_given, path = split_station_and_file(argument)
    rows = []
    with open(path, newline="") as log:
        for row in csv.DictReader(log):
            sender = (row.get("station") or station_given or "").upper()
            if not sender:
                sys.exit(f"{path} does not name its station. Give it as STATION={path}")
            clip = row["clip"].replace("\\", "/").split("/")[-1]
            rows.append(SentRow(
                sender=sender,
                cue=parse_int(row.get("cue")),
                clip=clip,
                frames_low=parse_int(row.get("frames_low")),
                frames_high=parse_int(row.get("frames_high")),
                frames_sent=parse_int(row.get("frames_sent")),
                ptt_down=parse_time(row.get("ptt_down")),
                ptt_up=parse_time(row.get("ptt_up")),
                result=row.get("result", ""),
            ))
    return rows


def read_heard_log(argument):
    listener, path = split_station_and_file(argument)
    if listener is None:
        sys.exit(f"A heard log does not name its station. Give it as STATION={path}")
    rows = []
    with open(path, newline="") as log:
        for row in csv.DictReader(log):
            if row["kind"] != "voice":
                continue
            gap_text = row.get("longest_gap_seconds") or ""
            rows.append(HeardRow(
                listener=listener,
                sender=row["station"].upper(),
                started=parse_time(row["started"]),
                frames=int(row["frames"]),
                started_by=row["started_by"],
                ended_by=row["ended_by"],
                longest_gap_seconds=float(gap_text) if gap_text else None,
            ))
    return rows


# ---------------------------------------------------------------------------
# Lining them up
# ---------------------------------------------------------------------------

def was_on_the_air(sent_row):
    """True if this row has both a Push to Talk down time and an up time."""
    return sent_row.ptt_down is not None and sent_row.ptt_up is not None


def intervals_overlap(first, second):
    """True if two transmissions had Push to Talk down at the same time."""
    return first.ptt_down < second.ptt_up and second.ptt_down < first.ptt_up


def pieces_heard(sent_row, heard_rows, margin):
    """The heard rows, from one listener, that belong to one sent row."""
    window_start = sent_row.ptt_down - margin
    window_end = sent_row.ptt_up + margin
    pieces = []
    for heard in heard_rows:
        if heard.sender != sent_row.sender or heard.matched:
            continue
        if window_start <= heard.started <= window_end:
            heard.matched = True
            pieces.append(heard)
    return pieces


def verdict_for(sent_row, pieces, frames_heard):
    if not pieces:
        return "not heard"
    if sent_row.frames_sent is not None:
        difference = sent_row.frames_sent - frames_heard
        if difference == 0:
            return "equal"
        if difference > 0:
            return f"short by {difference}"
        return f"over by {-difference}"
    # The sender's page count was not recorded. Fall back on the clip's length.
    if frames_heard in (sent_row.frames_low, sent_row.frames_high):
        return "a planned count (sent count not recorded)"
    return "not a planned count (sent count not recorded)"


def score(sent_rows, heard_by_listener, margin):
    """One result row for every transmission and every other station that was listening."""
    on_air = [row for row in sent_rows if was_on_the_air(row)]
    on_air.sort(key=lambda row: row.ptt_down)
    results = []

    for sent_row in on_air:
        for listener, heard_rows in heard_by_listener.items():
            if listener == sent_row.sender:
                continue

            pieces = pieces_heard(sent_row, heard_rows, margin)
            frames_heard = sum(piece.frames for piece in pieces)

            listener_was_transmitting = any(
                other.sender == listener and intervals_overlap(sent_row, other)
                for other in on_air
            )
            others_transmitting = sorted({
                other.sender for other in on_air
                if other.sender not in (sent_row.sender, listener)
                and intervals_overlap(sent_row, other)
            })

            gaps = [p.longest_gap_seconds for p in pieces if p.longest_gap_seconds is not None]
            difference = ""
            if pieces and sent_row.frames_sent is not None:
                difference = sent_row.frames_sent - frames_heard

            results.append({
                "cue": "" if sent_row.cue is None else sent_row.cue,
                "sender": sent_row.sender,
                "listener": listener,
                "clip": sent_row.clip,
                "frames_low": "" if sent_row.frames_low is None else sent_row.frames_low,
                "frames_high": "" if sent_row.frames_high is None else sent_row.frames_high,
                "frames_sent": "" if sent_row.frames_sent is None else sent_row.frames_sent,
                "frames_heard": frames_heard,
                "difference": difference,
                "pieces": len(pieces),
                "started_by": pieces[0].started_by if pieces else "",
                "ended_by": pieces[-1].ended_by if pieces else "",
                "longest_gap_seconds": f"{max(gaps):.3f}" if gaps else "",
                "listener_was_transmitting": "yes" if listener_was_transmitting else "no",
                "others_transmitting": " ".join(others_transmitting),
                "verdict": verdict_for(sent_row, pieces, frames_heard),
            })
    return results


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def print_sender_summary(sent_rows):
    """How each station's own sending went, before anyone else's hearing comes into it."""
    print("What each station sent")
    by_sender = defaultdict(list)
    for row in sent_rows:
        by_sender[row.sender].append(row)

    for sender in sorted(by_sender):
        rows = by_sender[sender]
        sent = [row for row in rows if row.result.startswith("sent")]
        late_start = sum(1 for row in sent if "started late" in row.result)
        late_release = sum(1 for row in sent if "released late" in row.result)
        counted = [row for row in sent if row.frames_sent is not None and row.frames_low is not None]
        planned = sum(1 for row in counted if row.frames_sent in (row.frames_low, row.frames_high))
        one_under = sum(1 for row in counted if row.frames_sent == row.frames_low - 1)
        other = len(counted) - planned - one_under

        print(f"  {sender}: {len(sent)} of {len(rows)} sent; "
              f"{late_start} started late, {late_release} released late")
        if counted:
            print(f"      sent count against the clip's length: {planned} at a planned count, "
                  f"{one_under} one frame under, {other} further off")
        else:
            print("      sent counts were not recorded in this log")


def print_pair_summary(results):
    """Sent against heard, for each sender and listener."""
    print()
    print("Sent against heard")
    by_pair = defaultdict(list)
    for row in results:
        by_pair[(row["sender"], row["listener"])].append(row)

    for (sender, listener) in sorted(by_pair):
        rows = by_pair[(sender, listener)]
        equal = sum(1 for row in rows if row["verdict"] == "equal")
        not_heard = sum(1 for row in rows if row["verdict"] == "not heard")
        unknown = sum(1 for row in rows if "not recorded" in row["verdict"])
        different = len(rows) - equal - not_heard - unknown
        with_counts = [row for row in rows if row["frames_sent"] != ""]
        frames_sent = sum(row["frames_sent"] for row in with_counts)
        frames_heard = sum(row["frames_heard"] for row in with_counts)

        line = (f"  {sender} heard by {listener}: {len(rows)} transmissions; "
                f"{equal} equal, {different} different, {not_heard} not heard")
        if unknown:
            line += f", {unknown} with no sent count"
        print(line)
        if with_counts:
            print(f"      frames: {frames_sent} sent, {frames_heard} heard, "
                  f"{frames_sent - frames_heard} missing")


def print_exceptions(results, limit):
    """Every transmission that was not heard exactly as sent, with what else was going on."""
    exceptions = [row for row in results
                  if row["verdict"] != "equal"
                  and not row["verdict"].startswith("a planned count")]
    print()
    if not exceptions:
        print("Every transmission was heard exactly as sent.")
        return

    print(f"Transmissions not heard exactly as sent: {len(exceptions)}")
    for row in exceptions[:limit]:
        notes = []
        if row["listener_was_transmitting"] == "yes":
            notes.append("listener was transmitting")
        if row["others_transmitting"]:
            notes.append(f"also on the air: {row['others_transmitting']}")
        if row["pieces"] > 1:
            notes.append(f"heard in {row['pieces']} pieces")
        if row["started_by"] not in ("", "start message"):
            notes.append(f"started by {row['started_by']}")
        if row["ended_by"] not in ("", "stop message"):
            notes.append(f"ended by {row['ended_by']}")
        cue = f"cue {row['cue']}" if row["cue"] != "" else row["clip"]
        note_text = f"  ({'; '.join(notes)})" if notes else ""
        print(f"  {cue}, {row['sender']} heard by {row['listener']}: "
              f"sent {row['frames_sent'] or '?'}, heard {row['frames_heard']}, "
              f"{row['verdict']}{note_text}")
    if len(exceptions) > limit:
        print(f"  ... and {len(exceptions) - limit} more; see the results file")


def print_unexplained(heard_by_listener):
    """Things a station heard that match nothing in the sent logs."""
    unexplained = [heard for rows in heard_by_listener.values() for heard in rows
                   if not heard.matched]
    if not unexplained:
        return
    print()
    print(f"Heard, but matching nothing in the sent logs: {len(unexplained)}")
    for heard in unexplained[:10]:
        print(f"  {heard.listener} heard {heard.sender} at "
              f"{heard.started.strftime('%H:%M:%S')}, {heard.frames} frames")


def main():
    parser = argparse.ArgumentParser(
        description="Compare what every station sent with what every other station heard."
    )
    parser.add_argument("--sent", nargs="+", required=True, metavar="FILE",
                        help="sent logs from robot_ptt.py (STATION=FILE if the log "
                             "was not made from a cue sheet)")
    parser.add_argument("--heard", nargs="+", required=True, metavar="STATION=FILE",
                        help="heard logs from observer.py, each with the station it was recorded on")
    parser.add_argument("--output", default="results.csv",
                        help="results file to write (default: %(default)s)")
    parser.add_argument("--margin-seconds", type=float, default=1.0,
                        help="allowance for clock differences when matching (default: %(default)s)")
    parser.add_argument("--show", type=int, default=40,
                        help="how many exceptions to print (default: %(default)s)")
    arguments = parser.parse_args()

    sent_rows = []
    for argument in arguments.sent:
        sent_rows.extend(read_sent_log(argument))

    heard_by_listener = {}
    for argument in arguments.heard:
        rows = read_heard_log(argument)
        listener = split_station_and_file(argument)[0]
        heard_by_listener[listener] = rows

    results = score(sent_rows, heard_by_listener, timedelta(seconds=arguments.margin_seconds))

    with open(arguments.output, "w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=RESULT_COLUMNS)
        writer.writeheader()
        writer.writerows(results)

    print_sender_summary(sent_rows)
    print_pair_summary(results)
    print_exceptions(results, arguments.show)
    print_unexplained(heard_by_listener)
    print()
    print(f"Results written to {arguments.output}")


if __name__ == "__main__":
    main()
