"""Run without a desktop, a guest, or GTK."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from clipboard import Clipboard, Device, CHUNK, CONTROL, HEADER, HELLO, LIMIT, SIZE, packet, REPORT


class ClipboardTest(unittest.TestCase):
    def setUp(self):
        self.published = []
        self.clip = Clipboard(self.published.append)
        self.device = Device(self.clip)

    def test_fragmented_usb_and_descriptor(self):
        request = CONTROL.pack(128, 6, 0x81, 0, 0x2200, 0, len(REPORT))
        stream = HELLO + packet(100, 2**40, request)
        replies = [reply for byte in stream for reply in self.device.receive(bytes([byte]))]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[1], packet(100, 2**40, request + REPORT))

    def test_unicode_both_ways(self):
        text = "a" * (CHUNK - 1) + "🌍\nשלום\n"
        self.clip.host_copy(text)
        parts = [self.device.control(0xa1, 1, 0x300, 0, SIZE, b"") for _ in range(2)]
        self.assertEqual(HEADER.unpack_from(parts[1]), (b"RCB1", 1, CHUNK, len(text.encode())))
        for part in parts:
            self.assertEqual(self.published, [])
            self.assertEqual(self.device.control(0x21, 9, 0x300, 0, SIZE, part), b"")
        self.assertEqual(self.published, [text])
        self.assertEqual(self.clip.read(), bytes(SIZE))

    def test_directions_are_independent(self):
        send = Clipboard(self.published.append, to_host=False)
        receive = Clipboard(self.published.append, to_guest=False)
        send.host_copy("Ubuntu")
        report = send.read()
        self.assertFalse(send.write(report))
        receive.host_copy("ignored")
        self.assertEqual(receive.read(), bytes(SIZE))
        self.assertTrue(receive.write(report))
        self.assertEqual(self.published, ["Ubuntu"])

    def test_bad_or_incomplete_copies_are_not_published(self):
        self.clip.host_copy("a" * (LIMIT + 1))
        self.assertEqual(self.clip.read(), bytes(SIZE))
        for serial, offset, total, body in [(0, 0, 1, b"x"), (1, 0, LIMIT + 1, b"x"),
                                             (1, 1, 2, b"x"), (1, 0, 1, b"\xff"),
                                             (1, 0, 1, b"\0")]:
            report = HEADER.pack(b"RCB1", serial, offset, total) + body
            self.assertFalse(self.clip.write(report.ljust(SIZE, b"\0")))
        self.clip.host_copy("x" * (CHUNK + 1))
        first, last = self.clip.read(), self.clip.read()
        self.assertTrue(self.clip.write(first))
        self.device.request(3, 0, b"")
        self.assertFalse(self.clip.write(last))
        self.assertEqual(self.published, [])


if __name__ == "__main__":
    unittest.main()
