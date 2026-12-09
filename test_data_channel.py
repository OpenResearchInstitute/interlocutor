#!/usr/bin/env python3
"""
Tests for the data channel, file transfer, and receiver resynchronization.

Run with:  python3 -m pytest test_data_channel.py -v

These tests need no radio, no modem and no audio device. Frames go from
a sending station's DataChannel straight into a receiving station's
EnhancedMessageReceiver, through a little "air" function that can lose
frames on purpose.
"""

import hashlib
import os
import struct
import time

import pytest

from data_channel import DataChannel, frames_for_ip_packet
from enhanced_receiver import EnhancedMessageReceiver
from file_transfer import (
    FileTransferManager, chunk_size_for_frames, safe_file_name, pack_chunk,
    STATE_COMPLETE, STATE_INCOMPLETE, STATE_SENT, STATE_CANCELLED,
)
from radio_protocol import (
    OpulentVoiceProtocolWithIP, SimpleFrameReassembler, StationIdentifier,
    ipv4_packet_is_valid,
)


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

class Station:
    """One end of the link: a protocol, a data channel, and a receiver."""

    def __init__(self, callsign, tmp_path, max_backlog_bytes=16384, clock=time.monotonic):
        self.updates = []
        self.protocol = OpulentVoiceProtocolWithIP(StationIdentifier(callsign), dest_ip="127.0.0.1")
        # paced=False: these tests pull frames as fast as they can
        self.channel = DataChannel(self.protocol, max_backlog_bytes=max_backlog_bytes,
                                   paced=False, clock=clock)
        self.files = FileTransferManager(
            self.channel, self.protocol,
            receive_dir=str(tmp_path / f"received_by_{callsign}"),
            on_update=self.updates.append,
            clock=clock if clock is not time.monotonic else time.time,
        )
        self.receiver = EnhancedMessageReceiver(block_list=[])
        self.receiver.data_channel = self.channel
        self.receiver.own_station_ids = self.files.station_ids_in_use

    def hear(self, frame):
        """Receive one 134-byte frame from the air."""
        self.receiver._process_received_data_async(frame, ("127.0.0.1", 0))

    def last_state(self, direction):
        states = [u["state"] for u in self.updates if u["direction"] == direction]
        return states[-1] if states else None

    def stop(self):
        self.files.stop()


def run_air(sender, receiver, lose=lambda frame_number: False, max_frames=100000):
    """
    Move every frame the sender has to the receiver, in order.
    lose(frame_number) returns True for frames that vanish on the air.
    Returns the number of frames transmitted.
    """
    frame_number = 0
    while frame_number < max_frames:
        frame = sender.channel.next_frame()
        if frame is None:
            break
        assert len(frame) == 134
        if not lose(frame_number):
            receiver.hear(frame)
        frame_number += 1
    return frame_number


@pytest.fixture
def stations(tmp_path):
    alice = Station("W5NYV", tmp_path)
    bob = Station("KB5MU", tmp_path)
    yield alice, bob
    alice.stop()
    bob.stop()


def udp_packet(protocol, payload, port=40000):
    return protocol.create_udp_ip_packet(payload, port)


# ----------------------------------------------------------------------
# Packet validity and frame arithmetic
# ----------------------------------------------------------------------

def test_built_packets_are_valid_ipv4(stations):
    alice, _ = stations
    packet = udp_packet(alice.protocol, b"hello")
    assert ipv4_packet_is_valid(packet)
    assert not ipv4_packet_is_valid(packet[:-1])                 # wrong length
    damaged = bytearray(packet)
    damaged[12] ^= 0x01                                          # flip a bit in the header
    assert not ipv4_packet_is_valid(bytes(damaged))
    assert not ipv4_packet_is_valid(b"")


def test_file_chunk_fills_exactly_the_frames_it_should(stations):
    alice, _ = stations
    for frames in (1, 2, 4):
        size = chunk_size_for_frames(frames)
        # 0xFF bytes: no zeros, so COBS overhead is at its worst
        datagram = pack_chunk(1, 0, b"\xff" * size)
        packet = udp_packet(alice.protocol, datagram, OpulentVoiceProtocolWithIP.PROTOCOL_PORT_FILE_TRANSFER)
        assert len(alice.protocol.create_data_frames(packet)) == frames
        assert frames_for_ip_packet(len(packet)) == frames
        # one more byte would spill into another frame
        bigger = udp_packet(alice.protocol, pack_chunk(1, 0, b"\xff" * (size + 1)),
                            OpulentVoiceProtocolWithIP.PROTOCOL_PORT_FILE_TRANSFER)
        assert len(alice.protocol.create_data_frames(bigger)) == frames + 1


# ----------------------------------------------------------------------
# DataChannel scheduling
# ----------------------------------------------------------------------

def test_backlog_is_bounded(tmp_path):
    station = Station("W5NYV", tmp_path, max_backlog_bytes=1000)
    packet = udp_packet(station.protocol, b"x" * 300)
    accepted = [station.channel.submit(packet) for _ in range(5)]
    assert accepted == [True, True, True, False, False]
    assert station.channel.get_stats()["packets_dropped_backlog_full"] == 2
    station.stop()


def test_preempted_packet_is_sent_again_in_full(stations):
    alice, bob = stations
    received = []
    bob.channel.set_default_sink(lambda packet, station: received.append(packet))

    long_packet = udp_packet(alice.protocol, os.urandom(500))      # 5 frames
    alice.channel.submit(long_packet)

    bob.hear(alice.channel.next_frame())      # frames 1 and 2 go out...
    bob.hear(alice.channel.next_frame())
    alice.channel.preempt()                   # ...then something more urgent arrives

    # The urgent thing: a one-frame text message.
    for frame in alice.protocol.create_text_frames("QRX"):
        bob.hear(frame)

    run_air(alice, bob)                       # data resumes: whole packet again
    assert received == [long_packet]
    assert alice.channel.get_stats()["packets_preempted"] == 1
    assert bob.receiver.stats["text_packets"] == 1     # the text got through intact
    assert bob.receiver.stats["resyncs"] == 1


def test_suspend_holds_data_until_resume(stations):
    alice, bob = stations
    alice.channel.submit(udp_packet(alice.protocol, b"waiting"))
    alice.channel.suspend()                   # PTT pressed
    assert alice.channel.next_frame() is None
    alice.channel.resume()                    # PTT released
    assert alice.channel.next_frame() is not None


def test_backlog_and_producers_take_turns(stations):
    alice, _ = stations
    produced = udp_packet(alice.protocol, b"from producer")
    submitted = udp_packet(alice.protocol, b"from backlog")
    alice.channel.add_producer(lambda: produced)       # always has more
    for _ in range(3):
        alice.channel.submit(submitted)

    sources = []
    for _ in range(6):
        frame = alice.channel.next_frame()
        sources.append("producer" if b"from producer" in frame else "backlog")
    assert sources.count("backlog") == 3 and sources.count("producer") == 3
    assert sources[0] != sources[1]                     # alternating, not one then the other


def test_pacing_never_exceeds_the_air_rate(tmp_path):
    """Asked 1000 times a second for 2 seconds, release about 50 frames, not 2000."""
    now = [0.0]
    protocol = OpulentVoiceProtocolWithIP(StationIdentifier("W5NYV"), dest_ip="127.0.0.1")
    channel = DataChannel(protocol, max_backlog_bytes=10**6, clock=lambda: now[0])
    packet = udp_packet(protocol, b"x" * 50)                 # one frame each
    for _ in range(200):
        channel.submit(packet)

    released = 0
    for _ in range(2000):
        now[0] += 0.001
        if channel.next_frame() is not None:
            released += 1
    assert 50 <= released <= 53                              # 25 per second, plus the small burst allowance


# ----------------------------------------------------------------------
# Receiver resynchronization after lost frames
# ----------------------------------------------------------------------

@pytest.mark.parametrize("lost_frame", [0, 1, 2, 3, 4])
def test_packet_after_a_lost_frame_still_arrives(stations, lost_frame):
    """Lose any one frame of a 5-frame packet; the NEXT packet must survive."""
    alice, bob = stations
    received = []
    bob.channel.set_default_sink(lambda packet, station: received.append(packet))

    first = udp_packet(alice.protocol, os.urandom(500))    # 5 frames
    second = udp_packet(alice.protocol, os.urandom(300))   # 3 frames
    alice.channel.submit(first)
    alice.channel.submit(second)
    run_air(alice, bob, lose=lambda n: n == lost_frame)

    assert first not in received
    assert second in received


def test_two_stations_interleaved_do_not_corrupt_each_other(tmp_path):
    alice, bob, carol = (Station(c, tmp_path) for c in ("W5NYV", "KB5MU", "W6ORI"))
    received = []
    carol.channel.set_default_sink(lambda packet, station: received.append((station, packet)))

    from_alice = udp_packet(alice.protocol, os.urandom(400))
    from_bob = udp_packet(bob.protocol, os.urandom(400))
    alice.channel.submit(from_alice)
    bob.channel.submit(from_bob)
    while True:                                   # strictly alternating frames
        a, b = alice.channel.next_frame(), bob.channel.next_frame()
        if a is None and b is None:
            break
        for frame in (a, b):
            if frame is not None:
                carol.hear(frame)

    assert ("W5NYV", from_alice) in received and ("KB5MU", from_bob) in received
    for station in (alice, bob, carol):
        station.stop()


def test_reassembler_gives_up_on_endless_debris():
    reassembler = SimpleFrameReassembler()
    for _ in range(1000):
        reassembler.add_frame_payload(b"\x01" * 122)       # never a delimiter
    assert len(reassembler.buffer) <= SimpleFrameReassembler.MAX_BUFFER_BYTES


# ----------------------------------------------------------------------
# File transfer
# ----------------------------------------------------------------------

def test_file_arrives_verified(stations):
    alice, bob = stations
    content = os.urandom(5000)
    alice.files.send_file("notes.bin", content)
    run_air(alice, bob)

    assert alice.last_state("outgoing") == STATE_SENT
    assert bob.last_state("incoming") == STATE_COMPLETE
    saved = bob.updates[-1]["saved_as"]
    assert open(saved, "rb").read() == content


def test_lost_frames_are_reported_not_hidden(stations):
    alice, bob = stations
    content = os.urandom(5000)
    alice.files.send_file("notes.bin", content)
    # Frame 0 is the announcement; after that each chunk is two frames.
    run_air(alice, bob, lose=lambda n: n in (11, 12, 31))

    final = bob.updates[-1]
    assert final["state"] == STATE_INCOMPLETE
    assert final["missing"] == 2          # frames 11+12 are one chunk, frame 31 is in another
    assert final["saved_as"] is None      # nothing unverified is saved


def test_a_long_voice_transmission_does_not_make_a_file_look_stalled(tmp_path):
    """
    Found on two real laptops: the sender pressed Push to Talk for seven
    seconds in the middle of a file. No pieces arrive while they talk,
    and the receiver wrongly announced "Incomplete, 450 of 629 pieces
    missing", then carried on and finished. While we can hear the sender
    talking, their file is waiting, not stalled.
    """
    now = [5000.0]
    alice = Station("W5NYV", tmp_path)
    bob = Station("W6ORI", tmp_path, clock=lambda: now[0])

    alice.files.send_file("dative-verbs.jpg", os.urandom(6000))
    run_air(alice, bob, max_frames=21)                     # a third of the way in...
    assert bob.last_state("incoming") == "receiving"

    alice.channel.suspend()                                # ...the sender presses Push to Talk
    for _ in range(175):                                   # and talks for seven seconds
        now[0] += 0.040
        for frame in alice.protocol.create_audio_frames(os.urandom(80)):
            bob.hear(frame)
        bob.files.check_for_stalls()
    assert bob.last_state("incoming") == "receiving"       # still waiting patiently

    alice.channel.resume()                                 # Push to Talk released
    run_air(alice, bob)
    assert bob.last_state("incoming") == STATE_COMPLETE
    assert not [u for u in bob.updates if u["state"] == STATE_INCOMPLETE]
    alice.stop(); bob.stop()


def test_a_sender_who_just_stops_is_still_reported(tmp_path):
    """The other side of the coin: silence with no voice IS a stall."""
    now = [5000.0]
    alice = Station("W5NYV", tmp_path)
    bob = Station("W6ORI", tmp_path, clock=lambda: now[0])
    alice.files.send_file("notes.txt", os.urandom(6000))
    run_air(alice, bob, max_frames=21)

    now[0] += 7.0                                          # seven seconds of nothing at all
    bob.files.check_for_stalls()
    assert bob.last_state("incoming") == STATE_INCOMPLETE
    alice.stop(); bob.stop()


def test_sending_again_fills_only_the_holes(stations):
    alice, bob = stations
    content = os.urandom(5000)
    alice.files.send_file("notes.bin", content)
    run_air(alice, bob, lose=lambda n: n in (10, 30))
    assert bob.last_state("incoming") == STATE_INCOMPLETE

    # Second attempt loses different frames; between the two, every piece arrives.
    alice.files.send_file("notes.bin", content)
    run_air(alice, bob, lose=lambda n: n in (20, 40))

    final = bob.updates[-1]
    assert final["state"] == STATE_COMPLETE
    assert open(final["saved_as"], "rb").read() == content


def test_file_survives_losing_the_first_announcement(stations):
    alice, bob = stations
    content = os.urandom(3000)
    alice.files.send_file("late.bin", content)
    run_air(alice, bob, lose=lambda n: n == 0)        # frame 0 is the announcement
    assert bob.last_state("incoming") == STATE_COMPLETE


def test_damaged_chunk_is_rejected(stations):
    alice, bob = stations
    content = os.urandom(1000)
    alice.files.send_file("x.bin", content)
    frame_number = 0
    while True:
        frame = alice.channel.next_frame()
        if frame is None:
            break
        if frame_number == 3:                          # flip one bit of file data
            frame = bytearray(frame)
            frame[100] ^= 0x10
            frame = bytes(frame)
        bob.hear(frame)
        frame_number += 1
    assert bob.last_state("incoming") == STATE_INCOMPLETE


def test_cancel_tells_the_receiver(stations):
    alice, bob = stations
    status = alice.files.send_file("big.bin", os.urandom(20000))
    run_air(alice, bob, max_frames=20)
    assert alice.files.cancel(int(status["transfer_id"], 16))
    run_air(alice, bob)
    assert alice.last_state("outgoing") == STATE_CANCELLED
    assert bob.last_state("incoming") == STATE_CANCELLED


def test_file_in_progress_finishes_under_the_old_station_id(stations):
    """Shift change at a Field Day station: the operator changes the station identifier mid-file."""
    alice, bob = stations
    first = os.urandom(5000)
    alice.files.send_file("log_shift1.adi", first)
    run_air(alice, bob, max_frames=20)                 # part way through...

    new_id = StationIdentifier("W6ORI")                 # ...the next operator takes over
    alice.protocol.station_id = new_id
    alice.protocol.station_id_bytes = new_id.to_bytes()

    second = os.urandom(2000)
    alice.files.send_file("log_shift2.adi", second)    # queued behind the first
    run_air(alice, bob)

    finished = {u["name"]: u for u in bob.updates if u["state"] == STATE_COMPLETE}
    assert finished["log_shift1.adi"]["station"] == "W5NYV"     # whole file under the old identifier
    assert finished["log_shift2.adi"]["station"] == "W6ORI"      # the next file under the new one
    assert open(finished["log_shift1.adi"]["saved_as"], "rb").read() == first
    assert open(finished["log_shift2.adi"]["saved_as"], "rb").read() == second
    assert not [u for u in bob.updates if u["state"] == STATE_INCOMPLETE]


def test_previous_operator_is_heard_from_another_station(stations, monkeypatch):
    """
    Field Day: W5NYV hands this station over to W6ORI, walks to a tent
    across the park, and transmits as W5NYV from a different station.
    This station must hear that. It must only ignore W5NYV while one of
    its OWN files is still going out under that identifier.
    """
    import file_transfer
    alice, bob = stations                      # alice starts as W5NYV; bob is KB5MU
    w5nyv = alice.protocol.station_id_bytes
    heard = []
    alice.channel.set_default_sink(lambda packet, station: heard.append(station))

    def someone_transmits_as(callsign):
        """A different station on the air under this identifier."""
        other = OpulentVoiceProtocolWithIP(StationIdentifier(callsign), dest_ip="127.0.0.1")
        for frame in other.create_data_frames(udp_packet(other, b"hello from the tent")):
            alice.hear(frame)

    someone_transmits_as("W5NYV")
    assert heard == []                         # before the handover: that is us, ignored

    alice.files.send_file("log.adi", os.urandom(3000))
    run_air(alice, bob, max_frames=10)         # a file is part way out as W5NYV...
    new_id = StationIdentifier("W6ORI")         # ...when W6ORI takes over
    alice.protocol.station_id = new_id
    alice.protocol.station_id_bytes = new_id.to_bytes()

    assert alice.files.station_ids_in_use() == {w5nyv, new_id.to_bytes()}
    someone_transmits_as("W5NYV")
    assert heard == []                         # our own file is still going out as W5NYV

    run_air(alice, bob)                        # the file finishes
    monkeypatch.setattr(file_transfer, "OWN_ID_GRACE_SECONDS", 0.0)   # and its last frames clear
    assert alice.files.station_ids_in_use() == {new_id.to_bytes()}

    someone_transmits_as("W5NYV")
    assert heard == ["W5NYV"]                  # the previous operator, from the tent: heard
    someone_transmits_as("W6ORI")
    assert heard == ["W5NYV"]                  # our own new identifier: ignored


def test_old_station_id_is_held_until_its_last_frame_has_really_left(tmp_path):
    """
    The operator changes the station identifier, and then keys up and
    talks for a minute just as the file's very last packet is going out.
    That packet is still ours, still under the old identifier, however
    long the voice transmission lasts. The old identifier is released
    only once the packet has left, plus the round-trip allowance.
    """
    import file_transfer
    now = [1000.0]
    alice = Station("W5NYV", tmp_path, clock=lambda: now[0])
    bob = Station("KB5MU", tmp_path)
    w5nyv = alice.protocol.station_id_bytes

    # A long file name, so that the closing packet needs two frames and
    # can be caught half way.
    alice.files.send_file("field_day_log_saturday_evening_shift_one_station_a.adi", os.urandom(2000))
    run_air(alice, bob, max_frames=6)
    new_id = StationIdentifier("W6ORI")                 # handover, mid-file
    alice.protocol.station_id, alice.protocol.station_id_bytes = new_id, new_id.to_bytes()

    # Send until the file transfer has handed over its last packet...
    while alice.last_state("outgoing") != STATE_SENT:
        bob.hear(alice.channel.next_frame())
    # ...and at that moment the operator presses Push to Talk.
    alice.channel.suspend()
    assert alice.channel.get_stats()["packets_preempted"] == 1    # the last packet was cut off

    now[0] += 60.0                                     # a long over
    assert w5nyv in alice.files.station_ids_in_use()   # still ours: the packet has not gone yet

    alice.channel.resume()                             # Push to Talk released
    run_air(alice, bob)                                # the last packet goes out, as W5NYV
    assert bob.last_state("incoming") == STATE_COMPLETE
    assert w5nyv in alice.files.station_ids_in_use()   # just left; may still be in the air

    now[0] += file_transfer.OWN_ID_GRACE_SECONDS + 0.1
    assert alice.files.station_ids_in_use() == {new_id.to_bytes()}   # released

    alice.stop(); bob.stop()


def test_size_limits(stations):
    alice, _ = stations
    with pytest.raises(ValueError):
        alice.files.send_file("empty.txt", b"")
    with pytest.raises(ValueError):
        alice.files.send_file("huge.bin", b"x" * (alice.files.max_file_bytes + 1))


@pytest.mark.parametrize("hostile, expected", [
    ("../../etc/passwd", "passwd"),
    ("..\\..\\windows\\system.ini", "system.ini"),
    (".bashrc", "bashrc"),
    ("a\x00b\nc.txt", "abc.txt"),
    ("", "unnamed_file"),
    ("/", "unnamed_file"),
])
def test_received_file_names_cannot_escape(hostile, expected):
    assert safe_file_name(hostile) == expected


# ----------------------------------------------------------------------
# TUN interface helpers (the device itself needs Linux and root)
# ----------------------------------------------------------------------

def test_tun_filter(stations, tmp_path):
    tun_interface = pytest.importorskip("tun_interface")
    alice, _ = stations
    tun = tun_interface.TunInterface(alice.channel, address_file=str(tmp_path / "tun_address.yaml"))

    def packet_to(dest_ip, port):
        packet = bytearray(udp_packet(alice.protocol, b"x", port))
        packet[16:20] = bytes(int(part) for part in dest_ip.split("."))
        return bytes(packet)

    assert tun._should_transmit(packet_to("10.1.2.3", 5000))
    assert not tun._should_transmit(packet_to("224.0.0.251", 5353))      # mDNS
    assert not tun._should_transmit(packet_to("255.255.255.255", 67))    # broadcast
    assert not tun._should_transmit(packet_to("10.1.2.3", 57374))        # looks like chat
    assert not tun._should_transmit(packet_to("10.1.2.3", 57377))        # looks like a file piece
    assert tun._should_transmit(packet_to("10.1.2.3", 57376))            # datagram port: general data
    assert not tun._should_transmit(b"\x60" + b"\x00" * 39)              # IPv6


def test_port_numbers():
    assert OpulentVoiceProtocolWithIP.PROTOCOL_PORT_DATAGRAM == 57376
    assert OpulentVoiceProtocolWithIP.PROTOCOL_PORT_FILE_TRANSFER == 57377
    assert 57376 not in OpulentVoiceProtocolWithIP.RESERVED_UDP_PORTS
    assert 57377 in OpulentVoiceProtocolWithIP.RESERVED_UDP_PORTS


def test_datagram_port_packet_crosses_the_link_unchanged(stations):
    """
    A UDP packet to the datagram port (57376) is general data. It must
    reach the far station's network interface exactly as it was sent,
    and must not be mistaken for a file transfer.
    """
    alice, bob = stations
    delivered = []
    bob.channel.set_default_sink(lambda packet, station: delivered.append((station, packet)))

    weather_report = b"temp=21.5C wind=12kt gust=19kt baro=1013.2hPa"
    packet = udp_packet(alice.protocol, weather_report,
                        OpulentVoiceProtocolWithIP.PROTOCOL_PORT_DATAGRAM)
    assert alice.channel.submit(packet)
    run_air(alice, bob)

    assert delivered == [("W5NYV", packet)]
    assert packet.endswith(weather_report)
    assert bob.updates == []          # the file transfer code never saw it


def test_tun_address_is_chosen_once_and_kept(stations, tmp_path):
    """The address belongs to the computer: random the first time, then always the same."""
    tun_interface = pytest.importorskip("tun_interface")
    alice, _ = stations
    address_file = str(tmp_path / "tun_address.yaml")

    first = tun_interface.TunInterface(alice.channel, address_file=address_file)
    assert first.address.startswith("10.") and first.address.endswith("/8")
    assert first.address not in ("10.0.0.0/8", "10.255.255.255/8")

    # A later start, and a start after the station identifier has changed:
    # the same address both times. Nothing about it depends on the call sign.
    assert tun_interface.TunInterface(alice.channel, address_file=address_file).address == first.address
    new_id = StationIdentifier("W6ORI")
    alice.protocol.station_id, alice.protocol.station_id_bytes = new_id, new_id.to_bytes()
    assert tun_interface.TunInterface(alice.channel, address_file=address_file).address == first.address

    # Another computer (its own file) gets its own address. So does a second
    # interface on this computer, for a second radio, sharing the same file.
    other = tun_interface.TunInterface(alice.channel, address_file=str(tmp_path / "other.yaml"))
    second_radio = tun_interface.TunInterface(alice.channel, name="opv1", address_file=address_file)
    assert len({first.address, other.address, second_radio.address}) == 3
    assert tun_interface.TunInterface(alice.channel, name="opv1", address_file=address_file).address == second_radio.address

    # An address the operator sets wins, and does not disturb the saved one.
    chosen = tun_interface.TunInterface(alice.channel, address="10.1.2.3/8", address_file=address_file)
    assert chosen.address == "10.1.2.3/8"
    assert tun_interface.TunInterface(alice.channel, address_file=address_file).address == first.address


def test_random_addresses_are_spread_out():
    tun_interface = pytest.importorskip("tun_interface")
    addresses = {tun_interface.random_address() for _ in range(500)}
    assert len(addresses) > 490            # 500 draws from 16 million: collisions are rare
