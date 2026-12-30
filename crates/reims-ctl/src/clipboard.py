"""One USB HID device for a single QEMU, carried over its private usbredir socket."""

import os
import socket
import struct
import sys

# Vendor usage page FF31, usage 1. One unnumbered 1024-byte feature report.
# Interrupt IN is idle. Both transfers use endpoint zero, so the guest can
# poll for a new copy without keeping a USB read outstanding.
VID, PID = 0x1234, 0x5243
REPORT = bytes.fromhex("06 31 ff 09 01 a1 01 15 00 26 ff 00 75 08 "
                       "95 01 09 02 81 02 96 00 04 09 03 b1 02 c0")
HID = bytes.fromhex("09 21 11 01 00 01 22") + struct.pack("<H", len(REPORT))
DEVICE = (bytes.fromhex("12 01 00 02 00 00 00 40") +
          struct.pack("<HH", VID, PID) + bytes.fromhex("00 01 00 00 00 01"))
CONFIG = (bytes.fromhex("09 02 22 00 01 01 00 80 19 09 04 00 00 01 03 00 00 00") +
          HID + bytes.fromhex("07 05 81 03 01 00 0a"))
HEADER = struct.Struct("<4sIII")
SIZE = 1024
CHUNK = SIZE - HEADER.size
LIMIT = 1024 * 1024


class Clipboard:
    def __init__(self, publish, *, to_guest=True, to_host=True):
        self.publish = publish
        self.to_guest = to_guest
        self.to_host = to_host
        self.serial = 0
        self.reset()

    def reset(self):
        self.outgoing = b""
        self.offset = 0
        self.incoming = bytearray()
        self.transfer = None

    def host_copy(self, text):
        if not self.to_guest:
            return
        self.reset()
        if text and len(text) <= LIMIT and "\0" not in text:
            data = text.encode("utf-8")
            if len(data) <= LIMIT:
                self.serial = self.serial % 0xffffffff + 1
                self.outgoing = data

    def read(self):
        if not self.outgoing:
            return bytes(SIZE)
        part = self.outgoing[self.offset:self.offset + CHUNK]
        header = HEADER.pack(b"RCB1", self.serial, self.offset, len(self.outgoing))
        self.offset += len(part)
        if self.offset == len(self.outgoing):
            self.outgoing = b""
        return (header + part).ljust(SIZE, b"\0")

    def write(self, report):
        if not self.to_host or len(report) != SIZE:
            return False
        magic, serial, offset, total = HEADER.unpack_from(report)
        if magic != b"RCB1" or not serial or not 0 < total <= LIMIT:
            return False
        if offset == 0:
            self.reset()
            self.transfer = (serial, total)
        if self.transfer != (serial, total) or offset != len(self.incoming):
            return False
        self.incoming.extend(report[HEADER.size:HEADER.size + min(CHUNK, total - offset)])
        if len(self.incoming) == total:
            self.transfer = None
            try:
                text = self.incoming.decode("utf-8")
            except UnicodeDecodeError:
                return False
            finally:
                self.incoming.clear()
            if "\0" in text:
                return False
            self.publish(text)
        return True


# usbredirproto.h. Hello uses a 32-bit id. XHCI requires 64-bit ids,
# endpoint packet sizes and 32-bit bulk lengths after negotiation.
CAPS = (1 << 4) | (1 << 5) | (1 << 6)
HELLO = struct.pack("<III64sI", 0, 68, 0, b"Reims clipboard", CAPS)
PACKET = struct.Struct("<IIQ")
CONTROL = struct.Struct("<BBBBHHH")


def packet(kind, tag, body):
    return PACKET.pack(kind, len(body), tag) + body


def connect_device():
    interfaces = bytearray(132)
    interfaces[0] = 1
    interfaces[36] = 3  # HID
    endpoints = bytearray([255] * 32 + [0] * 128)
    for index in (0, 16, 17):
        endpoints[index] = 3 if index == 17 else 0
        struct.pack_into("<H", endpoints, 96 + 2 * index, 1 if index == 17 else 64)
    endpoints[32 + 17] = 10
    return (packet(4, 0, interfaces) + packet(5, 0, endpoints) +
            packet(1, 0, struct.pack("<BBBBHH", 1, 0, 0, 0, VID, PID)))


class Device:
    def __init__(self, clipboard):
        self.clipboard = clipboard
        self.config = 0
        self.idle = 0
        self.ready = False
        self.buffer = bytearray()

    def receive(self, data):
        self.buffer.extend(data)
        while True:
            header = PACKET if self.ready else struct.Struct("<III")
            if len(self.buffer) < header.size:
                return
            kind, length, tag = header.unpack_from(self.buffer)
            if length > 65536:
                raise ValueError("oversized USB request")
            end = header.size + length
            if len(self.buffer) < end:
                return
            body = bytes(self.buffer[header.size:end])
            del self.buffer[:end]
            if not self.ready:
                if kind != 0 or len(body) < 68 or struct.unpack_from("<I", body, 64)[0] & CAPS != CAPS:
                    raise ValueError("incompatible usbredir peer")
                self.ready = True
                yield connect_device()
            else:
                yield self.request(kind, tag, body)

    def request(self, kind, tag, body):
        if kind == 3:  # bus reset
            self.config = self.idle = 0
            self.clipboard.reset()
        elif kind in (6, 7):
            if kind == 6:
                if body not in (b"\0", b"\1"):
                    return packet(8, tag, bytes([4, self.config]))
                self.config = body[0]
            return packet(8, tag, bytes([0, self.config]))
        elif kind in (9, 10):
            return packet(11, tag, bytes([4 if any(body) else 0, 0, 0]))
        elif kind in (15, 16):
            return packet(17, tag, bytes([0, 0x81]))
        elif kind == 100:
            ep, req, typ, _, value, index, length = CONTROL.unpack_from(body)
            reply = self.control(typ, req, value, index, length, body[CONTROL.size:])
            status = 4 if reply is None else 0  # STALL unsupported requests
            payload = (reply or b"")[:length]
            actual = len(payload) if ep or status else length
            return packet(100, tag, CONTROL.pack(ep, req, typ, status, value, index, actual) + payload)
        return b""

    def control(self, typ, req, value, index, length, data):
        if req == 6 and typ in (0x80, 0x81):
            return {0x100: DEVICE, 0x200: CONFIG, 0x2100: HID, 0x2200: REPORT}.get(value)
        if req == 0 and typ in (0x80, 0x81, 0x82):
            return b"\0\0"
        if index != 0:
            return None
        if (typ, req) == (0x21, 10):
            self.idle = value >> 8
            return b""
        if (typ, req) == (0xa1, 2):
            return bytes([self.idle])
        if value == 0x300 and length == SIZE:
            if (typ, req) == (0xa1, 1):
                return self.clipboard.read()
            if (typ, req) == (0x21, 9) and self.clipboard.write(data):
                return b""
        return None


def main():
    # A background Wayland client has no focused surface. Use the desktop's
    # X11 clipboard (XWayland on Ubuntu), which can own a selection without one.
    os.environ["GDK_BACKEND"] = "x11"
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, Gdk, GLib

    if not Gtk.init_check()[0]:
        sys.exit("clipboard: cannot open the desktop")
    if sys.argv[1] == "--check":
        return
    with socket.socket(socket.AF_UNIX) as peer:
        peer.settimeout(3)
        peer.connect(sys.argv[1])
        pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if pid != int(sys.argv[2]) or uid != os.getuid():
            sys.exit("clipboard: unexpected QEMU peer")
        desktop = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        owner = None

        def publish(text):
            nonlocal owner
            desktop.set_text(text, -1)
            owner = Gdk.selection_owner_get(Gdk.SELECTION_CLIPBOARD)

        clipboard = Clipboard(publish)
        device = Device(clipboard)
        revision = 0

        def changed(board, event):
            nonlocal revision
            if not clipboard.to_guest:
                return
            revision += 1
            current = revision
            clipboard.reset()

            def received(_, text, unused):
                if current == revision:
                    clipboard.host_copy(text)

            if owner is None or event.owner != owner:
                board.request_text(received, None)

        # GTK owns the selection through an internal window. Identify our
        # own writes by their selection owner, not by comparing copied text.
        desktop.connect("owner-change", changed)
        peer.sendall(HELLO)

        def readable(fd, condition):
            try:
                data = peer.recv(16384)
                if data:
                    for reply in device.receive(data):
                        if reply:
                            peer.sendall(reply)
                    return True
            except (OSError, ValueError, struct.error):
                print("clipboard: USB connection ended", file=sys.stderr)
            Gtk.main_quit()
            return False

        GLib.io_add_watch(peer.fileno(), GLib.PRIORITY_DEFAULT, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, readable)
        Gtk.main()


if __name__ == "__main__":
    main()
