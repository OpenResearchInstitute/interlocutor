#!/usr/bin/env python3
"""
File Transfer for Interlocutor
==============================

Send a file to the other stations on the channel as Opulent Voice data
frames (priority 4), and collect the files they send.

How it rides the air
--------------------
A file is cut into pieces ("chunks"). Each chunk travels in its own UDP
datagram to port 57377, inside an ordinary IP packet, handed to the
DataChannel like any other data traffic. Chunks are sized so that one
datagram exactly fills a whole number of 40 ms frames (two by default).

Why checksums here
------------------
Opulent Voice frames have forward error correction but no checksum, and
a frame can be lost outright. So this layer checks its own work:

    - every chunk carries a CRC-32 of its contents
    - the announcement carries the SHA-256 hash of the whole file

The receiver therefore knows exactly which pieces it has, and whether
the finished file is identical to the one that was sent. It never saves
a file it could not verify.

Station identifier changes
--------------------------
The operator can change the station identifier while Interlocutor is
running (a new operator taking over a Field Day station, say). A file
that is already being sent finishes under the identifier it started
with, the same way a voice transmission in progress does. Files that
start afterwards go out under the new identifier.

There is no automatic "please send that again" in this version: the link
may be one-way, or through a repeater. Instead the receiver reports what
is missing, and remembers the good pieces. If the sender sends the same
file again, only the holes get filled.

A D&D way to picture it: the file is a long scroll cut into numbered
strips, each strip stamped with a seal (CRC-32). The courier first hands
over a note describing the scroll, including a seal for the whole thing
(SHA-256). Strips with broken seals are thrown away. When every strip is
present and the reassembled scroll matches the master seal, it is filed
in the library. If strips went missing on the road, the scribe keeps the
good ones and waits for the courier to come round again.

Datagram formats (all integers big-endian)
------------------------------------------
Every datagram starts with:

    magic        2 bytes   b"OF"  (Opulent Voice File)
    version      1 byte    1
    type         1 byte    1=ANNOUNCE  2=CHUNK  3=END  4=CANCEL
    transfer_id  4 bytes   random, chosen by the sender for this transfer

ANNOUNCE and END continue with:

    file_size    4 bytes
    chunk_size   2 bytes   bytes of file in every chunk but the last
    sha256       32 bytes  hash of the complete file
    name_length  1 byte
    name         UTF-8, name_length bytes

CHUNK continues with:

    index        4 bytes   0-based chunk number
    crc32        4 bytes   CRC-32 of the chunk contents
    contents     the rest of the datagram

ANNOUNCE is sent first and repeated every ANNOUNCE_INTERVAL chunks, so a
station that missed the start (or tuned in late) can still follow along.
END is sent twice after the last chunk.
"""

import hashlib
import os
import struct
import threading
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from data_channel import DataChannel, OutgoingPacket, frames_for_ip_packet, FRAMES_PER_SECOND
from radio_protocol import DebugConfig, OpulentVoiceProtocolWithIP

MAGIC = b"OF"
VERSION = 1

TYPE_ANNOUNCE = 1
TYPE_CHUNK = 2
TYPE_END = 3
TYPE_CANCEL = 4

COMMON_HEADER = struct.Struct("!2sBBI")       # magic, version, type, transfer_id
ANNOUNCE_BODY = struct.Struct("!IH32sB")      # file_size, chunk_size, sha256, name_length
CHUNK_HEADER = struct.Struct("!II")           # index, crc32

IP_AND_UDP_HEADER_BYTES = 20 + 8
ANNOUNCE_INTERVAL = 64        # repeat the announcement every this many chunks
END_REPEATS = 2
MAX_NAME_BYTES = 120

# After the last frame of a file has actually been released for
# transmission, it is still making its way through the radio (and may come
# back through a repeater) for a moment. Keep treating its station
# identifier as ours for this long. An estimate, with margin, of that
# round trip; worth measuring once a repeater is on the bench.
OWN_ID_GRACE_SECONDS = 2.0

# No pieces for this long, and no voice from the sender either: the
# transfer has stopped. Report what is missing. Time during which the
# sender is talking does not count, however long they talk; voice always
# wins, so their file is simply waiting its turn.
RECEIVE_STALL_SECONDS = 6.0
PARTIAL_KEEP_SECONDS = 1800   # keep the good pieces of an unfinished file this long
UPDATE_INTERVAL_SECONDS = 0.5 # progress reports to the user interface, at most

# Transfer states, as shown to the operator
STATE_QUEUED = "queued"
STATE_SENDING = "sending"
STATE_SENT = "sent"
STATE_RECEIVING = "receiving"
STATE_COMPLETE = "complete"        # received, every check passed, saved
STATE_INCOMPLETE = "incomplete"    # sender stopped, pieces are missing
STATE_FAILED = "failed"            # all pieces arrived but the file hash is wrong
STATE_CANCELLED = "cancelled"


def chunk_size_for_frames(frames_per_chunk: int) -> int:
    """
    Largest number of file bytes per chunk such that the chunk's IP
    packet fills no more than frames_per_chunk Opulent Voice frames.
    """
    ip_packet_length = frames_per_chunk * 122
    while frames_for_ip_packet(ip_packet_length) > frames_per_chunk:
        ip_packet_length -= 1
    return ip_packet_length - IP_AND_UDP_HEADER_BYTES - COMMON_HEADER.size - CHUNK_HEADER.size


def safe_file_name(name: str) -> str:
    """
    Reduce a file name received over the air to something safe to save:
    no directories, no control characters, no leading dots.
    """
    name = name.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
    name = name.strip().lstrip(".")
    return name[:100] or "unnamed_file"


def pack_announce(datagram_type: int, transfer_id: int, file_size: int,
                  chunk_size: int, sha256: bytes, name: str) -> bytes:
    name_bytes = name.encode("utf-8")[:MAX_NAME_BYTES]
    # Don't leave half of a multi-byte character at the cut.
    name_bytes = name_bytes.decode("utf-8", errors="ignore").encode("utf-8")
    return (COMMON_HEADER.pack(MAGIC, VERSION, datagram_type, transfer_id)
            + ANNOUNCE_BODY.pack(file_size, chunk_size, sha256, len(name_bytes))
            + name_bytes)


def pack_chunk(transfer_id: int, index: int, contents: bytes) -> bytes:
    return (COMMON_HEADER.pack(MAGIC, VERSION, TYPE_CHUNK, transfer_id)
            + CHUNK_HEADER.pack(index, zlib.crc32(contents))
            + contents)


def pack_cancel(transfer_id: int) -> bytes:
    return COMMON_HEADER.pack(MAGIC, VERSION, TYPE_CANCEL, transfer_id)


@dataclass
class OutgoingTransfer:
    """One file we are sending."""
    transfer_id: int
    name: str
    content: bytes
    chunk_size: int
    sha256: bytes
    size: int = 0                 # file size; kept after content is released
    # The station identifier this file goes out under, fixed at the
    # moment it starts sending. None while it is still waiting.
    station_id_bytes: Optional[bytes] = None
    station_name: Optional[str] = None
    state: str = STATE_QUEUED
    next_chunk: int = 0
    pending: deque = field(default_factory=deque)   # datagrams ready to go
    started_at: float = field(default_factory=time.time)
    last_update: float = 0.0

    @property
    def chunk_count(self) -> int:
        return max(1, -(-self.size // self.chunk_size))


@dataclass
class IncomingTransfer:
    """One file somebody is sending us."""
    transfer_id: int
    from_station: str
    name: Optional[str] = None            # None until an announcement arrives
    file_size: int = 0
    chunk_size: int = 0
    sha256: bytes = b""
    chunks: Dict[int, bytes] = field(default_factory=dict)
    state: str = STATE_RECEIVING
    saved_path: Optional[Path] = None
    started_at: float = 0.0
    last_activity: float = 0.0            # last piece, announcement, or voice from the sender
    last_update: float = 0.0
    rejected_chunks: int = 0              # failed their CRC-32

    @property
    def announced(self) -> bool:
        return self.name is not None

    @property
    def chunk_count(self) -> int:
        if not self.announced:
            return 0
        return max(1, -(-self.file_size // self.chunk_size))

    @property
    def missing_count(self) -> int:
        return self.chunk_count - len(self.chunks) if self.announced else 0


class FileTransferManager:
    """Sends files through the DataChannel and collects received ones."""

    def __init__(self, data_channel: DataChannel, protocol: OpulentVoiceProtocolWithIP,
                 receive_dir: str = "received_files", max_file_bytes: int = 1048576,
                 frames_per_chunk: int = 2,
                 on_update: Optional[Callable[[dict], None]] = None,
                 clock: Callable[[], float] = time.time):
        """
        receive_dir:      where verified received files are saved
        max_file_bytes:   largest file we will send or accept
        frames_per_chunk: 40 ms frames per chunk. Fewer frames lose less
                          when a frame is dropped; more frames waste less
                          on headers. Two is the default.
        on_update:        called with a status dictionary whenever a
                          transfer makes progress or changes state. May be
                          called from any thread; must not block.
        clock:            time source in seconds, replaceable for tests
        """
        self.data_channel = data_channel
        self.protocol = protocol
        self.receive_dir = Path(receive_dir)
        self.max_file_bytes = max_file_bytes
        self.frames_per_chunk = frames_per_chunk
        self.chunk_size = chunk_size_for_frames(frames_per_chunk)
        self.on_update = on_update
        self._clock = clock

        self._lock = threading.Lock()
        self._outgoing: deque = deque()                 # OutgoingTransfer, first is active
        self._finished_outgoing: Dict[int, OutgoingTransfer] = {}
        self._incoming: Dict[Tuple[str, int], IncomingTransfer] = {}
        self._running = True

        data_channel.add_producer(self._next_packet)
        data_channel.register_udp_port_sink(
            OpulentVoiceProtocolWithIP.PROTOCOL_PORT_FILE_TRANSFER, self._on_datagram)
        data_channel.add_sender_busy_listener(self._sender_is_busy)

        self._watchdog = threading.Thread(target=self._watch_for_stalls, daemon=True)
        self._watchdog.start()

    def stop(self) -> None:
        self._running = False

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    def send_file(self, name: str, content: bytes) -> dict:
        """
        Queue a file for transmission. Returns its status dictionary.
        Raises ValueError if the file is empty or too large.
        """
        if len(content) == 0:
            raise ValueError("The file is empty, so there is nothing to send.")
        if len(content) > self.max_file_bytes:
            raise ValueError(
                f"The file is {format_size(len(content))}. The largest file this station "
                f"will send is {format_size(self.max_file_bytes)}."
            )

        transfer = OutgoingTransfer(
            transfer_id=int.from_bytes(os.urandom(4), "big"),
            name=safe_file_name(name),
            content=bytes(content),
            chunk_size=self.chunk_size,
            sha256=hashlib.sha256(content).digest(),
            size=len(content),
        )
        with self._lock:
            self._outgoing.append(transfer)
        status = self._outgoing_status(transfer)
        self._report(status)
        return status

    def cancel(self, transfer_id: int) -> bool:
        """Stop sending a file. Tells the receivers so they stop waiting."""
        with self._lock:
            for transfer in self._outgoing:
                if transfer.transfer_id == transfer_id:
                    was_on_air = transfer.state == STATE_SENDING
                    transfer.state = STATE_CANCELLED
                    transfer.pending.clear()
                    if was_on_air:
                        # Stays in the queue until the cancel notice goes out.
                        transfer.pending.append(pack_cancel(transfer_id))
                    else:
                        self._outgoing.remove(transfer)
                        self._finished_outgoing[transfer_id] = transfer
                    status = self._outgoing_status(transfer)
                    break
            else:
                return False
        self._report(status)
        return True

    def _next_packet(self) -> Optional[bytes]:
        """
        DataChannel producer: the next IP packet of the file now being
        sent, or None. Runs in the audio callback thread.
        """
        status = None
        with self._lock:
            if not self._outgoing:
                return None
            transfer = self._outgoing[0]

            if transfer.state == STATE_QUEUED:
                transfer.state = STATE_SENDING
                transfer.started_at = self._clock()
                # From here on this file belongs to whoever is the
                # station right now, even if the identifier changes.
                transfer.station_id_bytes = self.protocol.station_id_bytes
                transfer.station_name = str(self.protocol.station_id)
                transfer.pending.append(self._announce(transfer, TYPE_ANNOUNCE))

            if not transfer.pending and transfer.state == STATE_SENDING:
                self._prepare_more(transfer)

            datagram = transfer.pending.popleft() if transfer.pending else None

            nothing_more_to_send = not transfer.pending and (
                transfer.state != STATE_SENDING or transfer.next_chunk == transfer.chunk_count)
            if nothing_more_to_send:
                # That was this transfer's last datagram (the final END, or
                # the cancel notice). Retire it now, so that a file queued
                # behind it starts in the very next frame slot.
                if transfer.state == STATE_SENDING:
                    transfer.state = STATE_SENT
                self._outgoing.popleft()
                self._finished_outgoing[transfer.transfer_id] = transfer
                transfer.content = b""      # free the memory
                status = self._outgoing_status(transfer)
            else:
                now = self._clock()
                if now - transfer.last_update >= UPDATE_INTERVAL_SECONDS:
                    transfer.last_update = now
                    status = self._outgoing_status(transfer)

        if status is not None:
            self._report(status)
        if datagram is None:
            return None
        ip_packet = self.protocol.create_udp_ip_packet(
            datagram, OpulentVoiceProtocolWithIP.PROTOCOL_PORT_FILE_TRANSFER)
        return OutgoingPacket(ip_packet, station_id_bytes=transfer.station_id_bytes)

    def station_ids_in_use(self) -> set:
        """
        The station identifiers this station is transmitting under right
        now. The receiver ignores frames carrying these (they are our
        own, heard back through a repeater or a loopback).

        Normally that is just the current identifier. If the operator
        changed the identifier while a file was being sent, the file is
        still going out under the old one, so both are ours until:
          - the file has no more pieces to hand over, and
          - the data channel has actually released the last frame under
            the old identifier (a voice transmission can hold that up
            for as long as the operator keeps talking), and
          - OWN_ID_GRACE_SECONDS have passed since that frame left.
        After that the old identifier is released: someone else may be
        using it, and we must hear them.
        """
        in_use = {self.protocol.station_id_bytes}
        with self._lock:
            if self._outgoing and self._outgoing[0].station_id_bytes:
                in_use.add(self._outgoing[0].station_id_bytes)
        in_use |= self.data_channel.pinned_station_ids_active(OWN_ID_GRACE_SECONDS)
        return in_use

    def _prepare_more(self, transfer: OutgoingTransfer) -> None:
        """Line up the next datagram(s) of this transfer. Caller holds the lock."""
        if transfer.next_chunk < transfer.chunk_count:
            index = transfer.next_chunk
            if index > 0 and index % ANNOUNCE_INTERVAL == 0:
                transfer.pending.append(self._announce(transfer, TYPE_ANNOUNCE))
            start = index * transfer.chunk_size
            transfer.pending.append(
                pack_chunk(transfer.transfer_id, index, transfer.content[start:start + transfer.chunk_size]))
            transfer.next_chunk += 1
            if transfer.next_chunk == transfer.chunk_count:
                for _ in range(END_REPEATS):
                    transfer.pending.append(self._announce(transfer, TYPE_END))

    def _announce(self, transfer: OutgoingTransfer, datagram_type: int) -> bytes:
        return pack_announce(datagram_type, transfer.transfer_id, transfer.size,
                             transfer.chunk_size, transfer.sha256, transfer.name)

    # ------------------------------------------------------------------
    # Receiving
    # ------------------------------------------------------------------

    def _on_datagram(self, datagram: bytes, from_station: str, ip_packet: bytes) -> None:
        """DataChannel sink for UDP port 57377."""
        if len(datagram) < COMMON_HEADER.size:
            return
        magic, version, datagram_type, transfer_id = COMMON_HEADER.unpack_from(datagram)
        if magic != MAGIC or version != VERSION:
            return
        body = datagram[COMMON_HEADER.size:]

        status = None
        with self._lock:
            key = (from_station, transfer_id)
            transfer = self._incoming.get(key)

            if datagram_type == TYPE_CANCEL:
                if transfer and transfer.state == STATE_RECEIVING:
                    transfer.state = STATE_CANCELLED
                    status = self._incoming_status(transfer)

            elif datagram_type in (TYPE_ANNOUNCE, TYPE_END):
                transfer = self._handle_announce(key, transfer, body)
                if transfer is not None:
                    status = self._check_progress(transfer, sender_finished=(datagram_type == TYPE_END))

            elif datagram_type == TYPE_CHUNK:
                transfer = self._handle_chunk(key, transfer, body)
                if transfer is not None:
                    status = self._check_progress(transfer, sender_finished=False)

        if status is not None:
            self._report(status)

    def _handle_announce(self, key, transfer: Optional[IncomingTransfer],
                         body: bytes) -> Optional[IncomingTransfer]:
        """Caller holds the lock."""
        if len(body) < ANNOUNCE_BODY.size:
            return None
        file_size, chunk_size, sha256, name_length = ANNOUNCE_BODY.unpack_from(body)
        name_bytes = body[ANNOUNCE_BODY.size:ANNOUNCE_BODY.size + name_length]
        if len(name_bytes) != name_length or chunk_size == 0 or file_size == 0:
            return None
        if file_size > self.max_file_bytes:
            DebugConfig.debug_print(
                f"📁 Ignoring {format_size(file_size)} file from {key[0]}: over this station's limit")
            return None

        if transfer is None:
            transfer = IncomingTransfer(transfer_id=key[1], from_station=key[0],
                                        started_at=self._clock(), last_activity=self._clock())
            self._incoming[key] = transfer
        if transfer.state in (STATE_COMPLETE, STATE_FAILED, STATE_CANCELLED):
            return None     # a repeat of something already dealt with

        if not transfer.announced:
            transfer.name = safe_file_name(name_bytes.decode("utf-8", errors="replace"))
            transfer.file_size = file_size
            transfer.chunk_size = chunk_size
            transfer.sha256 = sha256
            # Chunks that arrived before the announcement: keep only sane ones.
            transfer.chunks = {i: c for i, c in transfer.chunks.items() if i < transfer.chunk_count}
            self._adopt_earlier_pieces(transfer)

        transfer.last_activity = self._clock()
        if transfer.state == STATE_INCOMPLETE:
            transfer.state = STATE_RECEIVING
        return transfer

    def _adopt_earlier_pieces(self, transfer: IncomingTransfer) -> None:
        """
        If this station sent the same file before and we only got part
        of it, start from the pieces we already have. Caller holds the lock.
        """
        for key, earlier in list(self._incoming.items()):
            if (earlier is not transfer
                    and earlier.from_station == transfer.from_station
                    and earlier.state == STATE_INCOMPLETE
                    and earlier.sha256 == transfer.sha256
                    and earlier.chunk_size == transfer.chunk_size):
                for index, contents in earlier.chunks.items():
                    transfer.chunks.setdefault(index, contents)
                del self._incoming[key]

    def _handle_chunk(self, key, transfer: Optional[IncomingTransfer],
                      body: bytes) -> Optional[IncomingTransfer]:
        """Caller holds the lock."""
        if len(body) <= CHUNK_HEADER.size:
            return None
        index, crc32 = CHUNK_HEADER.unpack_from(body)
        contents = body[CHUNK_HEADER.size:]

        if transfer is None:
            # A chunk before any announcement. Hold on to it; the
            # announcement is repeated during the transfer.
            transfer = IncomingTransfer(transfer_id=key[1], from_station=key[0],
                                        started_at=self._clock(), last_activity=self._clock())
            self._incoming[key] = transfer
        if transfer.state not in (STATE_RECEIVING, STATE_INCOMPLETE):
            return None

        if zlib.crc32(contents) != crc32:
            transfer.rejected_chunks += 1
            return transfer
        if transfer.announced and index >= transfer.chunk_count:
            return None
        if index * len(contents) > self.max_file_bytes:
            return None     # would be beyond the largest file we accept

        transfer.chunks[index] = contents
        transfer.last_activity = self._clock()
        transfer.state = STATE_RECEIVING
        return transfer

    def _check_progress(self, transfer: IncomingTransfer, sender_finished: bool) -> Optional[dict]:
        """
        Finish the file if every piece is here; otherwise decide whether
        a progress report is due. Caller holds the lock.
        """
        if not transfer.announced:
            return None

        if transfer.missing_count == 0 and transfer.state == STATE_RECEIVING:
            self._finish(transfer)
            return self._incoming_status(transfer)

        if sender_finished and transfer.state == STATE_RECEIVING:
            transfer.state = STATE_INCOMPLETE
            return self._incoming_status(transfer)

        now = self._clock()
        if now - transfer.last_update >= UPDATE_INTERVAL_SECONDS:
            transfer.last_update = now
            return self._incoming_status(transfer)
        return None

    def _finish(self, transfer: IncomingTransfer) -> None:
        """All pieces present: verify the whole file and save it. Caller holds the lock."""
        content = b"".join(transfer.chunks[i] for i in range(transfer.chunk_count))
        if len(content) != transfer.file_size or hashlib.sha256(content).digest() != transfer.sha256:
            transfer.state = STATE_FAILED
            transfer.chunks = {}
            return

        try:
            station_dir = self.receive_dir / safe_file_name(transfer.from_station)
            station_dir.mkdir(parents=True, exist_ok=True)
            path = station_dir / transfer.name
            stem, suffix = path.stem, path.suffix
            number = 1
            while path.exists():
                path = station_dir / f"{stem}_{number}{suffix}"
                number += 1
            path.write_bytes(content)
        except OSError as e:
            print(f"✗ Could not save received file {transfer.name}: {e}")
            transfer.state = STATE_FAILED
            return

        transfer.saved_path = path
        transfer.state = STATE_COMPLETE
        transfer.chunks = {}        # free the memory
        print(f"\n📁 [{transfer.from_station}] sent file {transfer.name} "
              f"({format_size(transfer.file_size)}). Verified and saved to {path}")

    def _watch_for_stalls(self) -> None:
        """
        Once a second: if a file in progress has gone quiet, the sender
        stopped (or we lost them). Report what is missing. Also forget
        unfinished files that are too old to be worth keeping.
        """
        while self._running:
            time.sleep(1.0)
            self.check_for_stalls()

    def check_for_stalls(self) -> None:
        """One pass of the stall check. (Separate so that tests can call it.)"""
        reports = []
        now = self._clock()
        with self._lock:
            for key, transfer in list(self._incoming.items()):
                quiet_for = now - transfer.last_activity
                if transfer.state == STATE_RECEIVING and quiet_for > RECEIVE_STALL_SECONDS:
                    if transfer.announced:
                        transfer.state = STATE_INCOMPLETE
                        reports.append(self._incoming_status(transfer))
                    else:
                        del self._incoming[key]     # never learned what it was
                elif transfer.state == STATE_INCOMPLETE and quiet_for > PARTIAL_KEEP_SECONDS:
                    del self._incoming[key]
        for status in reports:
            self._report(status)

    def _sender_is_busy(self, from_station: str) -> None:
        """
        We are hearing voice from this station. If it is part way through
        sending us a file, the file is on hold while they talk, not
        stalled: keep waiting.
        """
        now = self._clock()
        with self._lock:
            for transfer in self._incoming.values():
                if transfer.from_station == from_station and transfer.state == STATE_RECEIVING:
                    transfer.last_activity = now

    # ------------------------------------------------------------------
    # Status for the user interface
    # ------------------------------------------------------------------

    def received_file_path(self, from_station: str, transfer_id: int) -> Optional[Path]:
        """Where a completed received file was saved, or None."""
        with self._lock:
            transfer = self._incoming.get((from_station, transfer_id))
            if transfer and transfer.state == STATE_COMPLETE:
                return transfer.saved_path
        return None

    def estimated_seconds(self, file_size: int) -> float:
        """Air time to send a file of this size if nothing interrupts it."""
        chunks = max(1, -(-file_size // self.chunk_size))
        frames = chunks * self.frames_per_chunk + (chunks // ANNOUNCE_INTERVAL + 1 + END_REPEATS) * 2
        return frames / FRAMES_PER_SECOND

    def _outgoing_status(self, transfer: OutgoingTransfer) -> dict:
        chunks_done = transfer.next_chunk
        if transfer.state == STATE_SENT:
            chunks_done = transfer.chunk_count
        remaining_chunks = transfer.chunk_count - chunks_done
        size = transfer.size
        return {
            "key": f"out-{transfer.transfer_id:08x}",
            "transfer_id": f"{transfer.transfer_id:08x}",
            "direction": "outgoing",
            "station": transfer.station_name or str(self.protocol.station_id),
            "name": transfer.name,
            "size": size,
            "size_text": format_size(size),
            "chunks_total": transfer.chunk_count,
            "chunks_done": chunks_done,
            "missing": 0,
            "state": transfer.state,
            "seconds_remaining": round(remaining_chunks * self.frames_per_chunk / FRAMES_PER_SECOND),
            "summary": self._summary_for_outgoing(transfer, size),
        }

    def _incoming_status(self, transfer: IncomingTransfer) -> dict:
        transfer.last_update = self._clock()
        return {
            "key": f"in-{transfer.from_station}-{transfer.transfer_id:08x}",
            "transfer_id": f"{transfer.transfer_id:08x}",
            "direction": "incoming",
            "station": transfer.from_station,
            "name": transfer.name,
            "size": transfer.file_size,
            "size_text": format_size(transfer.file_size),
            "chunks_total": transfer.chunk_count,
            "chunks_done": transfer.chunk_count if transfer.state == STATE_COMPLETE else len(transfer.chunks),
            "missing": 0 if transfer.state == STATE_COMPLETE else transfer.missing_count,
            "state": transfer.state,
            "seconds_remaining": None,
            "saved_as": str(transfer.saved_path) if transfer.saved_path else None,
            "summary": self._summary_for_incoming(transfer),
        }

    def _summary_for_outgoing(self, transfer: OutgoingTransfer, size: int) -> str:
        """One plain sentence that says where this transfer stands."""
        what = f"{transfer.name} ({format_size(size)})"
        if transfer.state == STATE_QUEUED:
            return f"Waiting to send {what}."
        if transfer.state == STATE_SENDING:
            return f"Sending {what}: piece {transfer.next_chunk} of {transfer.chunk_count}."
        if transfer.state == STATE_SENT:
            return (f"Sent {what}. All {transfer.chunk_count} pieces went out. "
                    f"This does not confirm that anyone received them.")
        return f"Cancelled sending {what}."

    def _summary_for_incoming(self, transfer: IncomingTransfer) -> str:
        what = f"{transfer.name} ({format_size(transfer.file_size)}) from {transfer.from_station}"
        if transfer.state == STATE_RECEIVING:
            return f"Receiving {what}: {len(transfer.chunks)} of {transfer.chunk_count} pieces."
        if transfer.state == STATE_COMPLETE:
            # Say where it is. The file is already safe on disk; nobody
            # has to press anything to keep it.
            return (f"Received {what}. Verified: it matches the file that was sent. "
                    f"Saved on the computer running Interlocutor, as {transfer.saved_path}")
        if transfer.state == STATE_INCOMPLETE:
            return (f"Incomplete: {what}. {transfer.missing_count} of {transfer.chunk_count} "
                    f"pieces are missing. If {transfer.from_station} sends it again, "
                    f"only the missing pieces are needed.")
        if transfer.state == STATE_FAILED:
            return f"Failed: {what} arrived damaged and was not saved."
        return f"{transfer.from_station} cancelled sending {transfer.name}."

    def _report(self, status: dict) -> None:
        if self.on_update is not None:
            try:
                self.on_update(status)
            except Exception as e:
                DebugConfig.debug_print(f"✗ File transfer update error: {e}")


def format_size(byte_count: int) -> str:
    """Human-readable file size: 512 bytes, 1.4 kB, 2.0 MB."""
    if byte_count < 1000:
        return f"{byte_count} bytes"
    if byte_count < 1000000:
        return f"{byte_count / 1000:.1f} kB"
    return f"{byte_count / 1000000:.1f} MB"
