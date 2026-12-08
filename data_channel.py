#!/usr/bin/env python3
"""
Data Channel for Interlocutor
=============================

Priority 4 traffic for the Opulent Voice Protocol: everything that is
not voice, control, or keyboard chat.

Domain model
------------
On the air, Opulent Voice already carries IP packets. Each packet is
COBS-encoded and spread across as many 40 ms frames as it needs. So
"sending data" comes down to one question: where do the IP packets come
from, and where do received ones go? The pieces are:

    IP packet     The unit of data traffic. Carried over the air unchanged.

    DataChannel   The one place data packets wait their turn to transmit,
                  and the one place received data packets are handed out.
                  It owns the backlog limit and the pre-emption rule.

    Producer      Something with a lot to send that can wait to be asked,
                  such as a file transfer. The channel asks a producer
                  for its next packet only when there is air time for it,
                  so a big file never builds up a backlog.

    Submitter     Something that pushes packets whenever it has them, such
                  as the TUN network interface. These go into a small
                  bounded queue. When the queue is full, new packets are
                  dropped. That is the normal, expected way for IP to
                  signal "this link is slower than you think", and TCP
                  slows itself down in response.

    Sink          Where received data packets go: a handler registered
                  for a UDP port (file transfer), or the default sink
                  (the TUN interface) for everything else.

A D&D way to picture it: voice, control, and chat act first in the
initiative order, every round (frame), without fail. The data channel
holds its action. It only gets a turn in rounds where nobody with higher
initiative wanted to act. If the fighter (voice) decides to act while the
wizard (data) is half way through casting a long spell (a multi-frame
packet), the spell is interrupted, not lost: the wizard starts that same
spell again from the top at the next opportunity.

Timing
------
AudioDrivenFrameManager calls next_frame() from the 40 ms audio callback
whenever the slot is free, so normally the sound card sets the pace. As
a safeguard the channel also keeps its own count: it never releases
data frames faster than the air can carry them (25 per second), apart
from a few frames of slack for callbacks that arrive bunched together.
Without this, a sound device that calls back too fast would pour frames
into the modem faster than real time and the modem would drop them.

Pre-emption
-----------
A data packet can span many frames (a 576-byte packet is 5 frames, or
200 ms). Frames of one packet must go out back to back, because the
receiver glues consecutive frame payloads together until it finds the
COBS delimiter. If anything of higher priority needs the channel in the
middle of a packet, the frame manager calls preempt(). The partly sent
packet is put back at the head of the line and sent again in full later.
The receiver recognizes and discards the abandoned front part (see
SimpleFrameReassembler.add_frame_payload in radio_protocol.py).

This follows the design in "Transmit Multiplexing for Opulent Voice"
(opv-cxx-demod/docs/OPV multiplexing.md).
"""

import struct
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from radio_protocol import DebugConfig, OpulentVoiceProtocolWithIP, ipv4_packet_is_valid

IP_PROTOCOL_UDP = 17

# Payload bytes in one Opulent Voice frame, and frames per second.
FRAME_PAYLOAD_BYTES = 122
FRAMES_PER_SECOND = 25

# How many data frames may go out back to back when the audio callback
# delivers several 40 ms slots in a bunch.
PACING_BURST_FRAMES = 3


@dataclass
class OutgoingPacket:
    """
    One IP packet waiting to be transmitted.

    station_id_bytes is normally None: the packet goes out under the
    station identifier that is current when its first frame is sent. A
    producer sets it to pin a packet to a particular identifier (a file
    that started before the operator changed the station identifier
    finishes under the identifier it started with).
    """
    ip_packet: bytes
    station_id_bytes: Optional[bytes] = None


class DataChannel:
    """Priority 4 transmit scheduling and receive routing for IP packets."""

    def __init__(self, protocol: OpulentVoiceProtocolWithIP, max_backlog_bytes: int = 16384,
                 paced: bool = True, clock: Callable[[], float] = time.monotonic):
        """
        protocol:          builds Opulent Voice frames from IP packets
        max_backlog_bytes: most bytes of submitted packets allowed to wait.
                           16 kB is about five seconds of air time.
        paced:             hold data frames to the real frame rate (see
                           "Timing" above). Tests turn this off.
        clock:             time source in seconds, replaceable for tests
        """
        self.protocol = protocol
        self.max_backlog_bytes = max_backlog_bytes

        # Pacing: a frame may go out when at least one "slot" has
        # accumulated. Slots accumulate at 25 per second, up to a small cap.
        self._paced = paced
        self._clock = clock
        self._slots_available = float(PACING_BURST_FRAMES)
        self._slots_updated_at = clock()

        # Everything below is shared between the audio callback thread,
        # the receiver thread, the TUN reader thread and the web server.
        self._lock = threading.Lock()

        # --- transmit side ---
        self._backlog = deque()          # OutgoingPackets waiting to go
        self._backlog_bytes = 0
        self._producers: List[Callable[[], Optional[OutgoingPacket]]] = []
        self._next_producer = 0          # round-robin position
        self._serve_backlog_next = True  # alternate backlog and producers
        self._in_flight_packet: Optional[OutgoingPacket] = None   # packet now on the air
        self._in_flight_frames = deque()                 # its frames not yet sent
        self._suspended = False          # True while voice has the channel
        # For each station identifier that packets were pinned to: when
        # the most recent frame under it was released (clock time).
        self._pinned_id_last_sent: Dict[bytes, float] = {}

        # --- receive side ---
        self._udp_port_sinks: Dict[int, Callable[[bytes, str, bytes], None]] = {}
        self._default_sink: Optional[Callable[[bytes, str], None]] = None
        self._sender_busy_listeners: List[Callable[[str], None]] = []

        self.stats = {
            'packets_submitted': 0,
            'packets_dropped_backlog_full': 0,
            'packets_sent': 0,
            'frames_sent': 0,
            'packets_preempted': 0,
            'packets_received': 0,
            'packets_received_no_sink': 0,
            'slots_held_by_pacing': 0,
        }

    # ------------------------------------------------------------------
    # Transmit side
    # ------------------------------------------------------------------

    def submit(self, ip_packet: bytes) -> bool:
        """
        Queue one IP packet for transmission. Returns False if the
        backlog is full and the packet was dropped.
        """
        with self._lock:
            if self._backlog_bytes + len(ip_packet) > self.max_backlog_bytes:
                self.stats['packets_dropped_backlog_full'] += 1
                return False
            self._backlog.append(OutgoingPacket(bytes(ip_packet)))
            self._backlog_bytes += len(ip_packet)
            self.stats['packets_submitted'] += 1
            return True

    def add_producer(self, producer: Callable[[], Optional[OutgoingPacket]]) -> None:
        """
        Register a producer: a function that returns its next packet (an
        OutgoingPacket, or just the IP packet as bytes), or None if it
        has nothing to send right now. It is called from the audio
        callback thread, so it must return quickly.
        """
        with self._lock:
            if producer not in self._producers:
                self._producers.append(producer)

    def remove_producer(self, producer: Callable[[], Optional[OutgoingPacket]]) -> None:
        with self._lock:
            if producer in self._producers:
                self._producers.remove(producer)
                self._next_producer = 0

    def next_frame(self) -> Optional[bytes]:
        """
        Return the next 134-byte frame of data traffic, or None if there
        is nothing to send. Call this once per free 40 ms slot.
        """
        with self._lock:
            if self._suspended:
                return None
            if self._paced and not self._slot_is_available():
                self.stats['slots_held_by_pacing'] += 1
                return None

            if not self._in_flight_frames:
                packet = self._take_next_packet()
                if packet is None:
                    return None
                self._in_flight_packet = packet
                self._in_flight_frames = deque(self.protocol.create_data_frames(
                    packet.ip_packet, station_id_bytes=packet.station_id_bytes))

            frame = self._in_flight_frames.popleft()
            self._slots_available -= 1.0
            if self._in_flight_packet.station_id_bytes:
                self._pinned_id_last_sent[self._in_flight_packet.station_id_bytes] = self._clock()
            self.stats['frames_sent'] += 1
            if not self._in_flight_frames:
                # That was the last frame of the packet.
                self._in_flight_packet = None
                self.stats['packets_sent'] += 1
            return frame

    def preempt(self) -> None:
        """
        Something of higher priority is taking the next frame. If a data
        packet is part way through, abandon it and put it back at the
        head of the line so it is sent again in full later.
        """
        with self._lock:
            self._abandon_in_flight()

    def suspend(self) -> None:
        """Voice is starting (PTT pressed). Stop sending data until resume()."""
        with self._lock:
            self._suspended = True
            self._abandon_in_flight()

    def resume(self) -> None:
        """Voice is finished (PTT released). Data may flow again."""
        with self._lock:
            self._suspended = False

    def _slot_is_available(self) -> bool:
        """Top up the pacing count from the clock. Caller holds the lock."""
        now = self._clock()
        self._slots_available = min(
            float(PACING_BURST_FRAMES),
            self._slots_available + (now - self._slots_updated_at) * FRAMES_PER_SECOND
        )
        self._slots_updated_at = now
        return self._slots_available >= 1.0

    def _abandon_in_flight(self) -> None:
        """Caller holds the lock."""
        if self._in_flight_packet is not None and self._in_flight_frames:
            self._backlog.appendleft(self._in_flight_packet)
            self._backlog_bytes += len(self._in_flight_packet.ip_packet)
            self.stats['packets_preempted'] += 1
        self._in_flight_packet = None
        self._in_flight_frames = deque()

    def _take_next_packet(self) -> Optional[OutgoingPacket]:
        """
        Choose the next packet to put on the air. Caller holds the lock.
        The backlog and the producers take turns so that neither a file
        transfer nor the network interface can starve the other.
        """
        for _ in range(2):
            serve_backlog = self._serve_backlog_next
            self._serve_backlog_next = not self._serve_backlog_next
            if serve_backlog:
                if self._backlog:
                    packet = self._backlog.popleft()
                    self._backlog_bytes -= len(packet.ip_packet)
                    return packet
            else:
                packet = self._ask_producers()
                if packet is not None:
                    return packet
        return None

    def _ask_producers(self) -> Optional[OutgoingPacket]:
        """Ask each producer once, starting after the one served last."""
        count = len(self._producers)
        for offset in range(count):
            index = (self._next_producer + offset) % count
            try:
                packet = self._producers[index]()
            except Exception as e:
                DebugConfig.debug_print(f"✗ Data producer error: {e}")
                packet = None
            if packet is not None:
                self._next_producer = (index + 1) % count
                if not isinstance(packet, OutgoingPacket):
                    packet = OutgoingPacket(bytes(packet))
                return packet
        return None

    def pinned_station_ids_active(self, within_seconds: float) -> set:
        """
        The station identifiers that packets here are pinned to and
        that are still "live" on the air: either a packet pinned to the
        identifier is still waiting to go out (however long that takes;
        a voice transmission may be holding it up), or the last frame
        under it left less than within_seconds ago and may still be
        making its way through the radio and a repeater.

        The receiver uses this to recognize this station's own frames.
        """
        with self._lock:
            now = self._clock()
            # Forget identifiers whose last frame is long gone.
            self._pinned_id_last_sent = {
                station_id: sent_at for station_id, sent_at in self._pinned_id_last_sent.items()
                if now - sent_at < within_seconds
            }
            active = set(self._pinned_id_last_sent)
            if self._in_flight_packet is not None and self._in_flight_packet.station_id_bytes:
                active.add(self._in_flight_packet.station_id_bytes)
            for packet in self._backlog:
                if packet.station_id_bytes:
                    active.add(packet.station_id_bytes)
            return active

    def has_traffic(self) -> bool:
        """Is there a packet on the air or waiting in the backlog?"""
        with self._lock:
            return bool(self._in_flight_frames or self._backlog)

    # ------------------------------------------------------------------
    # Receive side
    # ------------------------------------------------------------------

    def register_udp_port_sink(self, port: int, sink: Callable[[bytes, str, bytes], None]) -> None:
        """
        Deliver the UDP payload of packets addressed to this port to
        sink(udp_payload, from_station, ip_packet).
        """
        self._udp_port_sinks[port] = sink

    def set_default_sink(self, sink: Optional[Callable[[bytes, str], None]]) -> None:
        """
        Deliver every other received IP packet to sink(ip_packet,
        from_station). This is where the TUN interface attaches.
        """
        self._default_sink = sink

    def add_sender_busy_listener(self, listener: Callable[[str], None]) -> None:
        """
        Call listener(from_station) whenever we hear voice from a station.
        A station that is talking has put its own data on hold (voice
        always wins), so anything waiting for data from it should keep
        waiting, not conclude that the data has stopped.
        """
        self._sender_busy_listeners.append(listener)

    def sender_is_busy(self, from_station: str) -> None:
        """The receiver heard a voice frame from this station."""
        for listener in self._sender_busy_listeners:
            try:
                listener(from_station)
            except Exception as e:
                DebugConfig.debug_print(f"✗ Sender-busy listener error: {e}")

    def deliver(self, ip_packet: bytes, from_station: str) -> None:
        """
        Route one received IP packet that is not voice, text or control.
        Called by the receiver, in the order the packets arrived.
        """
        if not ipv4_packet_is_valid(ip_packet):
            return
        self.stats['packets_received'] += 1

        header_length = (ip_packet[0] & 0x0F) * 4
        if ip_packet[9] == IP_PROTOCOL_UDP and len(ip_packet) >= header_length + 8:
            dest_port = struct.unpack('!H', ip_packet[header_length + 2:header_length + 4])[0]
            sink = self._udp_port_sinks.get(dest_port)
            if sink is not None:
                sink(ip_packet[header_length + 8:], from_station, ip_packet)
                return

        if self._default_sink is not None:
            self._default_sink(ip_packet, from_station)
        else:
            self.stats['packets_received_no_sink'] += 1

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------

    def get_stats(self) -> dict:
        with self._lock:
            stats = self.stats.copy()
            stats['backlog_packets'] = len(self._backlog)
            stats['backlog_bytes'] = self._backlog_bytes
            stats['suspended'] = self._suspended
            return stats


def frames_for_ip_packet(ip_packet_length: int) -> int:
    """
    How many 40 ms frames one IP packet of this length occupies.
    COBS adds one byte per 254 bytes of packet, plus the delimiter.
    (Worst case; a packet that contains zero bytes can need fewer
    COBS code bytes, never more.)
    """
    cobs_length = ip_packet_length + (ip_packet_length // 254) + 1 + 1
    return -(-cobs_length // FRAME_PAYLOAD_BYTES)   # ceiling division
