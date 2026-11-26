#!/usr/bin/env python3
"""
ez1_blufi.py - Change the Wi-Fi network of an APsystems EZ1 micro-inverter over Bluetooth LE,
without the AP EasyPower app.

The EZ1 uses Espressif's BluFi provisioning protocol on a custom GATT service, with an
APsystems-specific Diffie-Hellman prime. See README.md for the full protocol description.

Usage:
  ez1_blufi.py scan
  ez1_blufi.py status   <BLE_MAC>
  ez1_blufi.py set-wifi <BLE_MAC> --ssid "MyIoTNetwork"          (password asked interactively)
  echo "secret" | ez1_blufi.py set-wifi <BLE_MAC> --ssid "MyIoTNetwork" --password-stdin

License: MIT
"""
import argparse
import asyncio
import getpass
import hashlib
import secrets
import sys

from bleak import BleakClient, BleakScanner
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# --------------------------------------------------------------------------------------
# Protocol constants
# --------------------------------------------------------------------------------------
SERVICE_UUID = "0000fffe-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000ff0a-0000-1000-8000-00805f9b34fb"   # app -> inverter (write with response)
NOTIFY_UUID = "0000ff0b-0000-1000-8000-00805f9b34fb"  # inverter -> app (notify)

# Diffie-Hellman group used by the EZ1 (differs from Espressif's default BluFi prime)
DH_P = int(
    "b3fab15a4b47642adb40561ec210bb2522156c0b555f98a755f580eea45d1003"
    "ea554a8dbb2df068be4efed4f0d9d3e0580c100939d2d885db2bb724a8be7216"
    "3fcad4dca3815671c8cc7fef5d9845da42ff52e67dd9b2e4660d9989b8c60d58"
    "9ada0663224037700fb6f5bb28c63a143e6680edd6b5ba133577268fbb3a4029",
    16,
)
DH_G = 2

# Frame control bits
FC_ENCRYPTED = 0x01
FC_CHECKSUM = 0x02
FC_DIR_DEVICE = 0x04
FC_REQUIRE_ACK = 0x08
FC_FRAG = 0x10

# Frame types (low 2 bits) and sub-types (high 6 bits)
CTRL, DATA = 0, 1
CTRL_ACK, CTRL_SET_SECURITY, CTRL_SET_OPMODE, CTRL_CONNECT_AP, CTRL_DISCONNECT_AP, CTRL_GET_STATUS = 0, 1, 2, 3, 4, 5
DATA_NEGOTIATE, DATA_STA_SSID, DATA_STA_PASSWORD, DATA_WIFI_STATUS, DATA_ERROR = 0, 2, 3, 15, 18

OPMODES = {0: "NULL", 1: "STA", 2: "SoftAP", 3: "STA+SoftAP"}
STA_STATES = {0: "connected", 1: "disconnected", 2: "connecting", 3: "connected (no IP)"}


def frame_type(kind, subtype):
    return (subtype << 2) | kind


def crc16(init, data):
    """CRC-16/CCITT (poly 0x1021) as used by BluFi: inverted in and out."""
    crc = (~init) & 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return (~crc) & 0xFFFF


def aes_cfb(key, seq, data, encrypt):
    """AES-128-CFB, IV = 16 bytes with the frame sequence number in byte 0."""
    iv = bytes([seq]) + bytes(15)
    c = Cipher(algorithms.AES(key), modes.CFB(iv))
    op = c.encryptor() if encrypt else c.decryptor()
    return op.update(data) + op.finalize()


class BlufiError(Exception):
    pass


class Ez1Blufi:
    def __init__(self, client, frame_size=20, debug=False):
        self.client = client
        self.frame_size = frame_size
        self.debug = debug
        self.tx_seq = -1
        self.rx_seq = -1
        self.key = None
        self.encrypt = False
        self.checksum = False
        self.queue = asyncio.Queue()
        self.rx_buf = bytearray()

    def log(self, *a):
        if self.debug:
            print("  [debug]", *a, file=sys.stderr)

    # ---------------------------------------------------------------- receive
    def on_notify(self, _handle, value):
        v = bytes(value)
        self.log("rx", v.hex())
        if len(v) < 4:
            return
        ftype, fc, seq, length = v[0], v[1], v[2], v[3]
        expected = (self.rx_seq + 1) & 0xFF
        if seq != expected:
            self.log(f"unexpected rx sequence {seq} (expected {expected})")
        self.rx_seq = seq
        data = v[4:4 + length]
        if fc & FC_ENCRYPTED:
            data = aes_cfb(self.key, seq, data, encrypt=False)
        if fc & FC_CHECKSUM and len(v) >= 6 + length:
            want = v[4 + length] | (v[5 + length] << 8)
            got = crc16(crc16(0, bytes([seq, length])), data)
            if want != got:
                self.log("bad checksum on received frame")
        if fc & FC_FRAG:
            self.rx_buf += data[2:]  # first 2 bytes = total remaining length
            return
        self.rx_buf += data
        self.queue.put_nowait((ftype & 3, ftype >> 2, bytes(self.rx_buf)))
        self.rx_buf = bytearray()

    async def receive(self, kind, subtype, timeout=10.0):
        while True:
            try:
                k, st, data = await asyncio.wait_for(self.queue.get(), timeout)
            except asyncio.TimeoutError:
                raise BlufiError(f"timeout waiting for frame kind={kind} subtype={subtype}")
            if (k, st) == (kind, subtype):
                return data
            if (k, st) == (DATA, DATA_ERROR):
                raise BlufiError(f"inverter reported error code {data[0] if data else '?'}")
            self.log(f"ignored frame kind={k} subtype={st} data={data.hex()}")

    # ---------------------------------------------------------------- send
    def _build(self, ftype, payload, encrypt, checksum, ack, frag):
        self.tx_seq = (self.tx_seq + 1) & 0xFF
        fc = (FC_ENCRYPTED if encrypt else 0) | (FC_CHECKSUM if checksum else 0) \
            | (FC_REQUIRE_ACK if ack else 0) | (FC_FRAG if frag else 0)
        body = payload or b""
        out = bytes([ftype, fc, self.tx_seq, len(body)])
        crc = crc16(crc16(0, bytes([self.tx_seq, len(body)])), body) if checksum else None
        if encrypt and body:
            body = aes_cfb(self.key, self.tx_seq, body, encrypt=True)
        out += body
        if crc is not None:
            out += bytes([crc & 0xFF, crc >> 8])
        return out

    async def _write(self, frame):
        self.log("tx", frame.hex())
        await self.client.write_gatt_char(WRITE_UUID, frame, response=True)

    async def send(self, ftype, data=None, encrypt=None, checksum=None, ack=False):
        encrypt = self.encrypt if encrypt is None else encrypt
        checksum = self.checksum if checksum is None else checksum
        if not data:
            await self._write(self._build(ftype, b"", encrypt, checksum, ack, False))
            return
        chunk = self.frame_size - (8 if checksum else 6)
        i = 0
        while i < len(data):
            part = data[i:i + chunk]
            i += len(part)
            remaining = len(data) - i
            if 0 < remaining <= 2:  # same rule as the official client: never leave a 1-2 byte tail
                part += data[i:]
                i = len(data)
                remaining = 0
            if remaining:
                total = remaining + len(part)
                part = bytes([total & 0xFF, total >> 8]) + part
            await self._write(self._build(ftype, part, encrypt, checksum, ack, remaining > 0))
            await asyncio.sleep(0.02)

    # ---------------------------------------------------------------- operations
    async def negotiate_security(self):
        """Diffie-Hellman key exchange, then enable AES + CRC on all following frames."""
        x = secrets.randbelow(DH_P - 3) + 2
        y = pow(DH_G, x, DH_P)
        p_b, g_b, y_b = DH_P.to_bytes(128, "big"), bytes([DH_G]), y.to_bytes(128, "big")
        total = len(p_b) + len(g_b) + len(y_b) + 6
        t = frame_type(DATA, DATA_NEGOTIATE)
        await self.send(t, bytes([0x00, total >> 8, total & 0xFF]), encrypt=False, checksum=False)
        body = bytes([0x01])
        for part in (p_b, g_b, y_b):
            body += bytes([len(part) >> 8, len(part) & 0xFF]) + part
        await self.send(t, body, encrypt=False, checksum=False)
        device_pub = int.from_bytes(await self.receive(DATA, DATA_NEGOTIATE), "big")
        if device_pub <= 1:
            raise BlufiError("invalid public key received from inverter")
        shared = pow(device_pub, x, DH_P)
        self.key = hashlib.md5(shared.to_bytes((shared.bit_length() + 7) // 8, "big")).digest()
        await self.send(frame_type(CTRL, CTRL_SET_SECURITY), bytes([0x03]), encrypt=False, checksum=True)
        self.encrypt = self.checksum = True

    async def wifi_status(self):
        await self.send(frame_type(CTRL, CTRL_GET_STATUS))
        d = await self.receive(DATA, DATA_WIFI_STATUS)
        res = {"opmode": OPMODES.get(d[0], d[0]), "sta_state": STA_STATES.get(d[1], d[1])}
        i = 3
        while i + 2 <= len(d):
            t, ln = d[i], d[i + 1]
            val = d[i + 2:i + 2 + ln]
            i += 2 + ln
            if t == 1:
                res["bssid"] = val.hex(":")
            elif t == 2:
                res["ssid"] = val.decode(errors="replace")
            else:
                res[f"tlv_{t}"] = val.hex()
        return res

    async def set_wifi(self, ssid, password):
        await self.send(frame_type(CTRL, CTRL_SET_OPMODE), bytes([1]), ack=True)  # station mode
        await self.receive(CTRL, CTRL_ACK)
        await self.send(frame_type(DATA, DATA_STA_SSID), ssid.encode())
        await asyncio.sleep(0.1)
        await self.send(frame_type(DATA, DATA_STA_PASSWORD), password.encode())
        await asyncio.sleep(0.1)
        await self.send(frame_type(CTRL, CTRL_CONNECT_AP), None, encrypt=False, checksum=False)


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------
def fmt(status):
    return ", ".join(f"{k}={v}" for k, v in status.items())


async def cmd_scan(args):
    print(f"Scanning for {args.timeout:.0f}s ...")
    devices = await BleakScanner.discover(timeout=args.timeout)
    found = [d for d in devices if (d.name or "").startswith("EZ1")]
    for d in found:
        print(f"{d.address}  {d.name}")
    if not found:
        print("No EZ1 inverter found (is it producing? the EZ1 is only powered when the panels get light).")


async def cmd_device(args):
    password = None
    if args.command == "set-wifi":
        password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else getpass.getpass("Wi-Fi password: ")
        if not 8 <= len(password) <= 64:
            sys.exit("Password must be 8-64 characters (WPA2-PSK).")
    async with BleakClient(args.mac, timeout=args.timeout) as client:
        b = Ez1Blufi(client, frame_size=args.frame_size, debug=args.debug)
        await client.start_notify(NOTIFY_UUID, b.on_notify)
        await b.negotiate_security()
        print("Secure session established.")
        print("Current Wi-Fi:", fmt(await b.wifi_status()))
        if args.command == "set-wifi":
            await b.set_wifi(args.ssid, password)
            print(f"Credentials for '{args.ssid}' sent, waiting for the inverter to connect ...")
            for _ in range(args.wait // 5):
                await asyncio.sleep(5)
                st = await b.wifi_status()
                print("  ", fmt(st))
                if st.get("ssid") == args.ssid and st.get("sta_state") == "connected":
                    print("Done: the inverter is connected to", args.ssid)
                    return
            sys.exit("The inverter did not report a connection to the new network in time "
                     "(wrong password? 5 GHz-only network? WPA3-only network?).")


def main():
    ap = argparse.ArgumentParser(description="APsystems EZ1 Wi-Fi provisioning over Bluetooth (BluFi).")
    ap.add_argument("--debug", action="store_true", help="hex dump of every frame")
    ap.add_argument("--timeout", type=float, default=20.0, help="BLE scan/connect timeout (s)")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("scan", help="list EZ1 inverters in range")
    for name, hlp in (("status", "show the current Wi-Fi status"), ("set-wifi", "join another Wi-Fi network")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("mac", help="Bluetooth address of the inverter (see 'scan')")
        p.add_argument("--frame-size", type=int, default=20, help="max BLE frame size (default 20)")
        if name == "set-wifi":
            p.add_argument("--ssid", required=True, help="2.4 GHz network name")
            p.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
            p.add_argument("--wait", type=int, default=30, help="seconds to wait for the connection")
    args = ap.parse_args()
    try:
        asyncio.run(cmd_scan(args) if args.command == "scan" else cmd_device(args))
    except BlufiError as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
