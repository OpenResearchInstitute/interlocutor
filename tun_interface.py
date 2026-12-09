#!/usr/bin/env python3
"""
TUN Network Interface for Interlocutor (Linux)
==============================================

Makes the Opulent Voice link look like a network interface, named opv0
by default. Any IP packet the operating system routes to opv0 is handed
to the DataChannel and goes out as data frames (priority 4). IP packets
received over the air that are not Interlocutor's own voice, text,
control or file transfer traffic are handed to the operating system
through the same interface. Ordinary programs (ping, netcat, anything
that speaks TCP or UDP) then work over the radio without knowing it is
there.

Read this before turning it on
------------------------------
The link carries about 3,000 bytes per second when nobody is talking,
and nothing while this station is transmitting voice. That is slower
than a 1990s dial-up modem. To keep that workable:

    - The MTU (largest packet) is small: 576 bytes by default. One such
      packet is five frames, a fifth of a second of air time. A small MTU
      also makes Linux switch IPv6 off for this interface (IPv6 needs at
      least 1280), which removes a lot of automatic background traffic.
    - The backlog is small and bounded (see DataChannel). When it is
      full, packets are dropped. TCP notices and slows down.
    - Multicast and broadcast packets are not transmitted. Service
      discovery chatter would otherwise fill the channel.
    - UDP packets addressed to the ports Interlocutor handles itself
      (57373 voice, 57374 text, 57375 control, 57377 file transfer) are
      not transmitted, so that network traffic cannot masquerade as
      voice, chat, control messages or file pieces at the far end.
      Port 57376 (datagram) is not one of those: it is the port for
      general data and passes through like any other.

Everything sent this way is transmitted on amateur radio frequencies
under this station's call sign. Many common programs encrypt their
traffic (HTTPS, SSH). Knowing what your programs send, and whether your
licence allows it, is the operator's responsibility.

Privileges
----------
Creating a network interface needs root (CAP_NET_ADMIN). There are two
ways to arrange that:

    1. Run Interlocutor as root. It creates and configures opv0 itself.

    2. Recommended: create the interface once, as root, owned by your
       own user. Interlocutor then runs unprivileged and just attaches:

           sudo ip tuntap add dev opv0 mode tun user $USER
           sudo ip addr add 10.1.2.3/8 dev opv0
           sudo ip link set dev opv0 mtu 576 txqueuelen 20 multicast off up

       (Interlocutor prints these commands, with this station's own
       address filled in, if it cannot configure the interface itself.)

Addresses
---------
Opulent Voice has no address plan for IP yet. Until it does, each
installation gets an address of its own in 10.0.0.0/8:

    - "auto" (the default): the first time the interface is turned on,
      Interlocutor picks an address at random and saves it in the file
      tun_address.yaml, under the interface's name. Every later start
      uses the saved address.
    - Or set one yourself: data.tun.address in the configuration file,
      or --tun-address on the command line. That always wins, and the
      saved file is left alone.

The address belongs to this computer, not to whoever is operating it.
The station identifier says who is transmitting and can be changed at
any time (a new operator taking over a Field Day station, say); the
address stays the same, so network connections carry on through the
change. Nothing about the address can be worked out from a call sign:
operators tell each other their addresses, or keep a list.

With about 16 million addresses to choose from, two stations picking
the same one by chance is very unlikely. If it ever happens, delete
tun_address.yaml on one of them, or set an address by hand.

Copying an Interlocutor directory from one computer to another copies
tun_address.yaml with it, and with it the address. Delete the file on
the copy.
"""

import fcntl
import os
import select
import struct
import subprocess
import sys
import threading
from pathlib import Path
from typing import Optional

import yaml

from data_channel import DataChannel
from radio_protocol import DebugConfig, OpulentVoiceProtocolWithIP

# From <linux/if_tun.h>
TUNSETIFF = 0x400454CA
IFF_TUN = 0x0001
IFF_NO_PI = 0x1000

IP_PROTOCOL_UDP = 17


ADDRESS_FILE = "tun_address.yaml"


def random_address() -> str:
    """
    An address chosen at random in 10.0.0.0/8, with its prefix length,
    such as "10.87.201.14/8". Never the network address 10.0.0.0 or the
    broadcast address 10.255.255.255.
    """
    while True:
        second, third, fourth = os.urandom(3)
        if (second, third, fourth) not in ((0, 0, 0), (255, 255, 255)):
            return f"10.{second}.{third}.{fourth}/8"


def saved_or_new_address(interface_name: str, address_file: str = ADDRESS_FILE) -> str:
    """
    This installation's own address for the named interface: the one
    saved in address_file, or, the first time, a new random one, which
    is then saved there.

    Addresses are saved per interface name, because several
    Interlocutors can share one computer and one directory (one per
    radio, each with its own interface: opv0, opv1, ...). Each needs an
    address of its own.
    """
    path = Path(address_file)
    saved_addresses = {}
    try:
        if path.exists():
            saved_addresses = (yaml.safe_load(path.read_text()) or {}).get("addresses", {}) or {}
    except (OSError, yaml.YAMLError) as e:
        print(f"⚠️ Could not read {address_file} ({e}); choosing a new address")

    if saved_addresses.get(interface_name):
        return str(saved_addresses[interface_name])

    address = random_address()
    saved_addresses[interface_name] = address
    try:
        path.write_text(
            "# Addresses of this computer's Opulent Voice network interfaces.\n"
            "# Each was chosen at random the first time the interface was turned on.\n"
            "# Delete an entry (or this file) to have a new address chosen.\n"
            + yaml.dump({"addresses": saved_addresses})
        )
    except OSError as e:
        print(f"⚠️ Could not save the address to {address_file} ({e}). "
              f"Using {address} for now; a different one will be chosen next time.")
    return address


class TunInterface:
    """Connects a Linux TUN device to the DataChannel."""

    def __init__(self, data_channel: DataChannel,
                 name: str = "opv0", address: str = "auto", mtu: int = 576,
                 configure: bool = True, address_file: str = ADDRESS_FILE):
        """
        name:      interface name
        address:   "auto" (chosen at random once, then saved), or an
                   address with prefix length ("10.1.2.3/8")
        mtu:       largest IP packet, in bytes
        configure: try to set the address and MTU and bring the interface
                   up. Set False if that was already done by an administrator.
        address_file: where the "auto" address is saved
        """
        self.data_channel = data_channel
        self.name = name
        self.address = saved_or_new_address(name, address_file) if address == "auto" else address
        self.mtu = mtu
        self.configure = configure

        self._fd: Optional[int] = None
        self._reader: Optional[threading.Thread] = None
        self._running = False

        self.stats = {
            'packets_from_os': 0,
            'packets_filtered': 0,
            'packets_dropped_backlog_full': 0,
            'packets_to_os': 0,
            'write_errors': 0,
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> bool:
        """Open the interface and start carrying traffic. Returns success."""
        if not sys.platform.startswith("linux"):
            print("✗ The TUN network interface is only available on Linux. "
                  "File transfer works on every platform.")
            return False

        try:
            self._fd = os.open("/dev/net/tun", os.O_RDWR)
            request = struct.pack("16sH", self.name.encode("ascii"), IFF_TUN | IFF_NO_PI)
            fcntl.ioctl(self._fd, TUNSETIFF, request)
        except OSError as e:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            print(f"✗ Could not open network interface {self.name}: {e}")
            self._print_setup_help()
            return False

        if self.configure and not self._configure_interface():
            self._print_setup_help()
            print(f"   Continuing: {self.name} is attached but may not be configured yet.")

        self._running = True
        self.data_channel.set_default_sink(self.write_packet)
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

        print(f"🌐 Data network interface {self.name} is on: address {self.address}, MTU {self.mtu}")
        return True

    def stop(self) -> None:
        self._running = False
        self.data_channel.set_default_sink(None)
        if self._reader:
            self._reader.join(timeout=2.0)
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _configure_interface(self) -> bool:
        """Set address and MTU and bring the interface up. Needs root."""
        commands = [
            ["ip", "addr", "replace", self.address, "dev", self.name],
            ["ip", "link", "set", "dev", self.name, "mtu", str(self.mtu),
             "txqueuelen", "20", "multicast", "off", "up"],
        ]
        for command in commands:
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired) as e:
                print(f"✗ Could not run '{' '.join(command)}': {e}")
                return False
            if result.returncode != 0:
                print(f"✗ '{' '.join(command)}' failed: {result.stderr.strip()}")
                return False
        return True

    def _print_setup_help(self) -> None:
        user = os.environ.get("USER", "your_user_name")
        print("   To set the interface up once, as an administrator, so that "
              "Interlocutor can use it without root:")
        print(f"     sudo ip tuntap add dev {self.name} mode tun user {user}")
        print(f"     sudo ip addr add {self.address} dev {self.name}")
        print(f"     sudo ip link set dev {self.name} mtu {self.mtu} txqueuelen 20 multicast off up")

    # ------------------------------------------------------------------
    # Operating system -> air
    # ------------------------------------------------------------------

    def _read_loop(self) -> None:
        while self._running:
            try:
                readable, _, _ = select.select([self._fd], [], [], 0.5)
                if not readable:
                    continue
                packet = os.read(self._fd, 65535)
            except OSError as e:
                # EIO here means the interface is not up yet; keep waiting.
                if self._running:
                    DebugConfig.debug_print(f"🌐 {self.name} read: {e}")
                    threading.Event().wait(0.5)
                continue

            self.stats['packets_from_os'] += 1
            if not self._should_transmit(packet):
                self.stats['packets_filtered'] += 1
                continue
            if not self.data_channel.submit(packet):
                self.stats['packets_dropped_backlog_full'] += 1

    def _should_transmit(self, packet: bytes) -> bool:
        """Keep background chatter and look-alike packets off the air."""
        if len(packet) < 20 or (packet[0] >> 4) != 4:
            return False                            # IPv4 only

        first_octet = packet[16]                    # destination address
        if 224 <= first_octet <= 239:
            return False                            # multicast
        if packet[16:20] == b"\xff\xff\xff\xff":
            return False                            # broadcast

        header_length = (packet[0] & 0x0F) * 4
        if packet[9] == IP_PROTOCOL_UDP and len(packet) >= header_length + 4:
            dest_port = struct.unpack("!H", packet[header_length + 2:header_length + 4])[0]
            if dest_port in OpulentVoiceProtocolWithIP.RESERVED_UDP_PORTS:
                return False                        # would look like voice/chat/control/file transfer
        return True

    # ------------------------------------------------------------------
    # Air -> operating system
    # ------------------------------------------------------------------

    def write_packet(self, ip_packet: bytes, from_station: str) -> None:
        """DataChannel default sink: hand a received packet to the OS."""
        if self._fd is None:
            return
        try:
            os.write(self._fd, ip_packet)
            self.stats['packets_to_os'] += 1
        except OSError as e:
            self.stats['write_errors'] += 1
            DebugConfig.debug_print(f"🌐 {self.name} write: {e}")

    def get_stats(self) -> dict:
        stats = self.stats.copy()
        stats['name'] = self.name
        stats['address'] = self.address
        stats['mtu'] = self.mtu
        stats['running'] = self._running
        return stats
