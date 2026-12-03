#!/usr/bin/env python3
"""
ugreen_ups_driver.py — NUT-compatible driver daemon for UGREEN US3000 UPS

Reads HID feature/interrupt reports directly via hidraw and exposes
UPS data over a TCP socket in NUT server protocol format.

Confirmed working with: UGREEN US3000, firmware V3.3, TrueNAS SCALE 25.10, NUT 2.8.0.
USB: VID 0x2b89 PID 0xffff

Usage:
    python ugreen_ups_driver.py [--hidraw /dev/hidrawX] [--port 3494] [--debug]

TrueNAS SCALE setup:
    This daemon runs on a separate port (e.g. 3494) and NUT dummy-ups proxies
    it to the standard NUT port (3493). The usbhid kernel driver must be bound
    to the device to create a hidraw node before starting this daemon.

    /etc/nut/ups.conf:
        [ugreen]
            driver = dummy-ups
            port = ugreen@localhost:3494
            desc = "UGREEN US3000"

    /etc/nut/upsmon.conf:
        MONITOR ugreen@localhost:3493 1 upsmon <password> MASTER

Stream report 0x71 byte map — V3.3 firmware
============================================
From captures on one unit (a mains outage in March 2026; an hour on mains and
a deliberate five-minute mains cut in December 2026) and the device's HID
report descriptor. The README has the evidence for each line.

The report is 64 bytes including the ID and arrives once a second. Fields are
big-endian and mean the same thing in every mode.

byte[7] — status. Only three values have ever been seen:
    0x26 = OL           on mains, not charging
    0x36 = OL CHRG      on mains, battery charging
    0x21 = OB           on battery (mains lost)

Published:
    [16-17]  u16 mV     input.voltage          (~18.9V on mains; on battery it
                                                shows the dead input rail
                                                discharging to ~0.39V)
    [18-19]  u16 mV     output.voltage         (18.8V on mains, passed through;
                                                12.0V on battery)
    [22-23]  u16 mV     battery.voltage        (~16.4V full, 4S Li-ion)
    [24-25]  u16 mA     output.current         (output V x this = ups.realpower)
    [29-30]  u16 mA     battery.current        (charge current: ~0.71A charging,
                                                ~0.01A at rest; positive)
    [31-32]  u16 mA     battery.current        (discharge current; negative)
    [35-42]  4x u16 mV  battery.cell.N.voltage (~4.10V full)
    [43]     byte %     battery.charge
    [46]     flags      ups.alarm, and RB in ups.status, from bit 7. The byte
                        is a copy of the PresentStatus byte of feature report
                        0x01 (0x31 on mains, 0x30 on battery, 0x35 charging)
    [27]     byte C     ups.temperature        (provisional: 38-41, board)
    [45]     byte C     battery.temperature    (provisional: 30-34, battery)

Computed:
    ups.realpower       output voltage x output current, W
    ups.load            ups.realpower / 120W (the rated output)
    battery.runtime     charge x USABLE_ENERGY_WH / ups.realpower, seconds

Decoded but not published:
    [20-21]  u16 mA     the output current again on mains, at a scale ~25% higher
    [28]     byte W     firmware's own load figure; uses [20-21] on mains, so it
                        reads high there and jumps when mains is cut
    [33-34]  u16 mV     battery voltage again, ~95mV above [22-23]

Not decoded:
    [8-13]              further state flags
    [26]                possibly a third temperature (climbs during a discharge)
    [44]                always 100

    Bytes [30] and [31], published as ups.load by earlier versions, are halves
    of the battery current fields [29-30] and [31-32].

    Hardware (per teardown): 4x SunPower INR18650-3000 (NMC, 3000mAh) in series.
    battery.voltage.nominal = "14" (3.6V/cell x 4). battery.capacity = "3" Ah
    (a 3000mAh pack, 43.2Wh); the UGREEN "12000mAh" figure sums the four cells.

Feature report map (meanings from the HID report descriptor). None is read in
normal running; --capture records the first eight for analysis.
    0x01          PresentStatus      byte 1 bits: 0 ACPresent, 1 BelowRemaining-
                                     CapacityLimit, 2 Charging, 4 Discharging
                                     (always set), 5 Good, 7 NeedReplacement.
                                     The same byte arrives in the stream as [46].
    0x06 [1]      RemainingCapacity  same value as stream [43]
    0x06 [2-5] LE RunTimeToEmpty     NOT used: 65535 on mains, and on battery
                                     always exactly 9 x the charge
    0x07 [6]      PercentLoad        NOT used: always 1
    0x08          RemainingCapacityLimit   reads 20
    0x0C          capacity information, not a status block
    0x0E          output voltage     whole volts: 19 on mains, 12 on battery
    0x11          input voltage      whole volts: 20 on mains, 0 on battery
    0x13          HighVoltageTransfer  reads 264, an AC threshold left over in
                                     the descriptor; not battery capacity
    0x09, 0x0A, 0xEE, 0x1F, 0x99     writable controls (delays, beeper, test);
                                     never read or written
"""

import os
import sys
import fcntl
import socket
import threading
import time
import argparse
import logging
from datetime import datetime, timezone

# HID constants
VENDOR_ID  = 0x2b89
PRODUCT_ID = 0xffff

# IOCTL: HIDIOCGFEATURE(size)
def HIDIOCGFEATURE(size):
    return (0xC0000000 | (size << 16) | (ord('H') << 8) | 0x07)

REPORT_SIZE = 65   # 1 byte report ID + 64 bytes data

# NUT protocol constants
NUT_VERSION   = "2.8.0"
DRIVER_NAME   = "ugreen-hid-py"
DRIVER_VER    = "0.2"

NOMINAL_POWER_W = 120  # rated output, from the device label (12V 10A, 120W max)

# Energy a full battery delivers at the output, in Wh. Measured on one unit at
# a 43-47W load, three times: 26.5 (March 2026, 100% -> 68%), 27.1 (December
# 2026, 96% -> 81%) and 26.1 (December 2026, 100% -> 40%). 26.5 is within 3%
# of all three; with it, the estimate at the start of the longest run
# predicted the time to reach 40% to within 2%. It is about 60% of the 43.2Wh
# on the nameplate, and has not been checked below 40% or at lighter loads.
USABLE_ENERGY_WH = 26.5

STALE_AFTER   = 10.0   # seconds without a stream report of known status before data is stale

# UPS state (shared between reader thread and server threads)
class UPSState:
    def __init__(self):
        self.lock = threading.Lock()
        self.vars = {
            "device.mfr":              "UGREEN",
            "device.model":            "US3000",
            "device.type":             "ups",
            "driver.name":             DRIVER_NAME,
            "driver.version":          DRIVER_VER,
            "driver.version.internal": DRIVER_VER,
            "ups.mfr":                 "UGREEN",
            "ups.model":               "US3000",
            "battery.charge.low":      "30",   # overridden by --low-battery
            "battery.voltage.nominal": "14",   # 4S Li-ion nominal — 4× INR18650-3000 in series, 3.6V/cell × 4 = 14.4V
            "output.voltage.nominal":  "12",   # DC output to NAS (confirmed label on device)
            "ups.realpower.nominal":   str(NOMINAL_POWER_W),
            "battery.capacity":        "3",    # Ah, as NUT defines it — 4× INR18650-3000 in series is a
                                               # 3000mAh pack at 14.4V (43.2Wh); the "12000mAh" on the
                                               # label sums the four cells
        }
        self.last_report = None   # time.monotonic() of the last stream report with a known status

    def mark_report_seen(self):
        with self.lock:
            self.last_report = time.monotonic()

    def snapshot(self):
        """Copy of the variables, or None if no stream report with a known status has arrived recently."""
        with self.lock:
            if self.last_report is None or time.monotonic() - self.last_report > STALE_AFTER:
                return None
            return dict(self.vars)


state = UPSState()


class CaptureLog:
    """Appends every raw report to a file as "UTC time,kind,hex" for analysis."""

    def __init__(self, path):
        self.file = open(path, "a", buffering=1)

    def record(self, kind, data):
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.file.write(f"{stamp},{kind},{bytes(data).hex()}\n")


capture = None   # a CaptureLog when --capture is given

# Feature reports are read only while capturing, for the record: everything
# the driver publishes is in the stream. Meanings are from the HID report
# descriptor: 0x01 status flags, 0x03 charger/converter status, 0x06 charge
# and runtime, 0x07 [6] PercentLoad, 0x08 RemainingCapacityLimit, 0x0E output
# voltage, 0x11 input voltage, 0x18 five 16-bit vendor values.
CAPTURE_FEATURES = (0x01, 0x03, 0x06, 0x07, 0x08, 0x0E, 0x11, 0x18)


# HID reader

def is_us3000(uevent):
    """True if a hidraw device's sysfs uevent text is the US3000.

    The HID_ID line reads bus:vendor:product in hex, zero-padded on some
    kernels (0003:00002B89:0000FFFF) and not on others.
    """
    for line in uevent.splitlines():
        if line.startswith("HID_ID="):
            try:
                _, vendor, product = (int(part, 16) for part in line[len("HID_ID="):].split(":"))
            except ValueError:
                return False
            return (vendor, product) == (VENDOR_ID, PRODUCT_ID)
    return False


def find_hidraw():
    """Find the hidraw node for VID:2b89 PID:ffff"""
    base = "/sys/class/hidraw"
    if not os.path.exists(base):
        return None
    for node in sorted(os.listdir(base)):
        uevent = os.path.join(base, node, "device", "uevent")
        try:
            with open(uevent) as f:
                if is_us3000(f.read()):
                    return f"/dev/{node}"
        except OSError:
            continue
    return None


def get_feature_report(fd, report_id):
    buf = bytearray(REPORT_SIZE)
    buf[0] = report_id
    try:
        length = fcntl.ioctl(fd, HIDIOCGFEATURE(REPORT_SIZE), buf)
        if capture:
            capture.record("feature", buf[:length])
        return buf
    except OSError as e:
        logging.debug(f"GET_FEATURE 0x{report_id:02X} failed: {e}")
        return None


def read_reports(fd, timeout):
    """Wait up to timeout seconds for stream reports and return all that are queued.

    Taking everything that is queued keeps the driver from falling behind the
    device. Raises OSError if the device has gone away.
    """
    import select
    rlist, _, _ = select.select([fd], [], [], timeout)
    reports = []
    while rlist:
        try:
            data = os.read(fd, 64)
        except BlockingIOError:
            break
        if not data:
            if reports:
                break   # hand over what arrived; the next call reports the loss
            raise OSError("hidraw device closed")
        reports.append(data)
    return reports


def decode_stream_report(data):
    """Decode the 0x71 interrupt stream report into UPS variables.

    The layout is the same in every mode; byte[7] is the status. See the
    module docstring for the byte map. A value of None withdraws a variable.
    """
    if not data or len(data) < 47:
        return {}
    if data[0] != 0x71:
        return {}

    updates = {}

    mode = data[7]
    if mode in (0x26, 0x36):
        updates["ups.status"] = "OL CHRG" if mode == 0x36 else "OL"
    elif mode == 0x21:
        updates["ups.status"] = "OB"

    # ups.alarm: byte [46] is a copy of the PresentStatus byte of feature report
    # 0x01, sent every second (bit 0 ACPresent, 1 BelowRemainingCapacityLimit,
    # 2 Charging, 4 Discharging, 5 Good, 7 NeedReplacement). It matched the
    # feature report at all 592 samples compared. Only bit 7 is used.
    updates["ups.alarm"] = "REPLACE BATTERY" if data[46] & 0x80 else None

    # -------------------------------------------------------------------------
    # Battery
    # -------------------------------------------------------------------------

    # battery.voltage: [22-23] BE u16 / 1000. The range only rejects values no
    # 4S pack can have; a low reading near the end of a discharge is real and
    # is the one that matters most.
    batt_v_raw = (data[22] << 8) | data[23]
    if 6000 < batt_v_raw < 20000:
        updates["battery.voltage"] = f"{batt_v_raw / 1000.0:.3f}"
    else:
        updates["battery.voltage"] = None

    # battery.charge: byte [43] raw %
    charge = data[43]
    if 0 <= charge <= 100:
        updates["battery.charge"] = str(charge)

    # Cell voltages: [35-36],[37-38],[39-40],[41-42] BE u16 / 1000 mV
    # Sum ≈ battery.voltage, confirming a 4S pack.
    # These are non-standard NUT variables but useful for cell balance monitoring.
    for i, idx in enumerate((35, 37, 39, 41), 1):
        mv = (data[idx] << 8) | data[idx + 1]
        updates[f"battery.cell.{i}.voltage"] = f"{mv / 1000.0:.3f}" if 1500 < mv < 5000 else None

    # battery.current: [29-30] BE u16 mA is the charge current and [31-32]
    # BE u16 mA the discharge current. Only one is ever non-zero, so the
    # difference gives a signed figure: positive while charging (a steady
    # 0.71A until it cuts off at 100%), negative on battery, about +0.01 at
    # rest. Two checks support the mA scale: the charge returned after a
    # discharge matches what was drawn to within 7%, and the step in battery
    # voltage when each current starts or stops gives the same pack
    # resistance, about 100 mOhm.
    charge_ma = (data[29] << 8) | data[30]
    discharge_ma = (data[31] << 8) | data[32]
    if charge_ma < 20000 and discharge_ma < 20000:
        updates["battery.current"] = f"{(charge_ma - discharge_ma) / 1000.0:.3f}"
    else:
        updates["battery.current"] = None

    # Temperatures, provisional. Bytes [27] and [45] behave like temperature
    # sensors in degrees C but have not been checked against a thermometer.
    # [45] reads 30-31 with the room at 25-26C and drifts up a few degrees
    # through a discharge and recharge; it follows the cell voltages and
    # charge in the packet and is taken to be the battery. [27] reads 38-39
    # and creeps up while charging; it is taken to be the board. Byte [26]
    # behaves like a third sensor, on the discharge path, and is not published.
    for name, raw in (("ups.temperature", data[27]), ("battery.temperature", data[45])):
        updates[name] = str(raw) if 0 < raw < 100 else None

    # -------------------------------------------------------------------------
    # Voltages. Same fields in every mode (confirmed by a mains-cut capture,
    # 2026-12-03). A value that is absent or implausible is withdrawn (None).
    # -------------------------------------------------------------------------

    # input.voltage: [16-17] BE u16 mV, the DC input from the power brick
    # (~18.9V). After mains is lost it shows the dead input rail discharging
    # (14V -> 0.4V within a minute). That is published as it is, not withdrawn:
    # dummy-ups in NUT 2.8.0 keeps the last value of a variable that
    # disappears, so withdrawing it would leave 18.9V showing through an outage.
    in_mv = (data[16] << 8) | data[17]
    if in_mv < 25000:
        updates["input.voltage"] = f"{in_mv / 1000.0:.3f}"
    else:
        updates["input.voltage"] = None

    # output.voltage: [18-19] BE u16 mV, the DC output to the NAS. On mains the
    # input is passed through (~18.8V); on battery it is regulated to 12.0V.
    # The device's own feature report 0x0E agrees (19 on mains, 12 on battery).
    out_mv = (data[18] << 8) | data[19]
    if 8000 < out_mv < 25000:
        updates["output.voltage"] = f"{out_mv / 1000.0:.3f}"
    else:
        updates["output.voltage"] = None

    # -------------------------------------------------------------------------
    # Load. Same fields in every mode.
    # -------------------------------------------------------------------------

    # output.current: [24-25] BE u16 mA, the current delivered to the NAS.
    # output voltage x this current is the load power: across a real mains cut
    # it read 45.5W in the minute before and 45.6W in the minute after, while
    # the NAS's draw was unchanged. (Earlier versions published this field as
    # input.current on mains and battery.current on battery.)
    #
    # Not used: [20-21] is the same current on mains at a scale about 25%
    # higher, and byte [28] is the firmware's own watts figure, which uses
    # [20-21] on mains and so jumps at a cut. Bytes [30] and [31], once taken
    # for load %, are halves of the battery current fields above.
    out_ma = (data[24] << 8) | data[25]
    if 0 < out_ma < 20000:
        updates["output.current"] = f"{out_ma / 1000.0:.3f}"
    else:
        updates["output.current"] = None

    # ups.realpower (W) and ups.load (% of the 120W rating)
    power_w = None
    if updates["output.voltage"] is not None and updates["output.current"] is not None:
        power_w = out_mv * out_ma / 1e6
        updates["ups.realpower"] = str(round(power_w))
        updates["ups.load"] = str(round(power_w / NOMINAL_POWER_W * 100))
    else:
        updates["ups.realpower"] = None
        updates["ups.load"] = None

    # battery.runtime: seconds the battery would last at the present load,
    # as charge x usable energy / power. On mains it answers "if the mains
    # failed now". The device offers nothing usable itself: [16-17], once
    # published here, is the input voltage, and its standard runtime report
    # (feature 0x06) is always exactly 9 x the charge whatever the load.
    if power_w is not None and power_w >= 1 and charge <= 100:
        updates["battery.runtime"] = str(int(charge / 100 * USABLE_ENERGY_WH * 3600 / power_w))
    else:
        updates["battery.runtime"] = None

    return updates


class StatusDebouncer:
    """Require 3 consecutive identical readings before publishing a status
    change, to avoid oscillation alerts. The first reading is published at once.

    The device's stream never signals low battery itself, so "OB LB" is
    published once it has been on battery with a low charge for 3 readings.
    """
    DEBOUNCE = 3

    def __init__(self):
        self.status = None
        self.candidate = None
        self.count = 0
        self.low_count = 0

    def update(self, reading, low_battery=False):
        """Take the status decoded from one report; return the status to publish."""
        if self.status is None or reading == self.status:
            self.status = reading
            self.candidate = None
            self.count = 0
        elif reading == self.candidate:
            self.count += 1
            if self.count >= self.DEBOUNCE:
                self.status = reading
        else:
            self.candidate = reading
            self.count = 1
        if self.status != reading:
            logging.debug(f"Status debounce: {reading} ({self.count}/{self.DEBOUNCE})")

        # Once reached, low battery holds until the UPS leaves battery power
        if self.status != "OB":
            self.low_count = 0
        elif self.low_count < self.DEBOUNCE:
            self.low_count = self.low_count + 1 if low_battery else 0
        if self.low_count >= self.DEBOUNCE:
            return "OB LB"
        return self.status


def publish(updates):
    """Apply decoded updates to the shared state. A None value removes the variable."""
    if not updates:
        return
    with state.lock:
        for k, v in updates.items():
            if v is None or v == "":
                state.vars.pop(k, None)
            else:
                state.vars[k] = v
    logging.debug(f"Updated: {updates}")


unknown_status_bytes = set()   # byte[7] values already warned about


def process_report(data, debouncer):
    """Decode one stream report and publish it."""
    updates = decode_stream_report(data)
    if not updates:
        return
    status_known = "ups.status" in updates
    if status_known:
        with state.lock:
            charge = updates.get("battery.charge", state.vars.get("battery.charge"))
            low = int(state.vars["battery.charge.low"])
        updates["ups.status"] = debouncer.update(
            updates["ups.status"], low_battery=charge is not None and int(charge) <= low)
        if updates["ups.alarm"]:
            updates["ups.status"] += " RB"   # the status token upsmon acts on
    elif data[7] not in unknown_status_bytes:
        unknown_status_bytes.add(data[7])
        logging.warning(f"Unknown status byte 0x{data[7]:02X} — ups.status not updated. "
                        f"Report: {data.hex()}")
    publish(updates)
    # A report whose status byte is not understood must not keep an old
    # ups.status looking current, so it does not count towards freshness.
    if status_known:
        state.mark_report_seen()


def read_device(fd):
    """Read and publish reports from an open hidraw device until it fails."""
    next_feature_poll = 0.0
    debouncer = StatusDebouncer()

    while True:
        # Stream reports arrive about once a second; handle each as it arrives
        for stream_data in read_reports(fd, timeout=1.5):
            if capture:
                capture.record("stream", stream_data)
            process_report(stream_data, debouncer)

        # While capturing, record the feature reports every ~10 seconds
        now = time.monotonic()
        if capture and now >= next_feature_poll:
            for report_id in CAPTURE_FEATURES:
                get_feature_report(fd, report_id)
            next_feature_poll = now + 10.0


def connect_and_read(hidraw_path):
    """Open the device and read from it until it fails (raises OSError).

    With no explicit path the device is detected afresh on every call, because
    the hidraw node number can change when the UPS is replugged.
    """
    path = hidraw_path or find_hidraw()
    if not path:
        raise OSError("UGREEN US3000 hidraw device not found")
    fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    logging.info(f"Opened {path}")
    try:
        read_device(fd)
    finally:
        os.close(fd)


def hid_reader_loop(hidraw_path):
    """Main HID polling loop — runs in a background thread."""
    while True:
        try:
            connect_and_read(hidraw_path)
        except OSError as e:
            logging.warning(f"HID error: {e} — retrying in 5s")
        except Exception as e:
            logging.error(f"Unexpected error in HID reader: {e}")

        time.sleep(5)


# A minimal viable NUT protocol server

UPS_NAME = "ugreen"

def handle_client(conn, addr):
    """Handle a single NUT client connection."""
    logging.debug(f"Client connected: {addr}")
    try:
        conn.settimeout(30)
        buf = ""
        while True:
            try:
                chunk = conn.recv(1024).decode("utf-8", errors="replace")
                if not chunk:
                    break
                buf += chunk
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if line:
                        response = process_command(line)
                        if response:
                            conn.sendall((response + "\n").encode())
                        if line.upper() == "LOGOUT":
                            return
            except socket.timeout:
                break
    except Exception as e:
        logging.debug(f"Client {addr} error: {e}")
    finally:
        conn.close()
        logging.debug(f"Client disconnected: {addr}")


def process_command(cmd):
    """Process a NUT protocol command and return response string."""
    parts = cmd.split()
    if not parts:
        return "ERR UNKNOWN-COMMAND"

    verb = parts[0].upper()

    # GET VER
    if verb == "VER":
        return f"Network UPS Tools upsd {NUT_VERSION}"

    # NETVER
    if verb == "NETVER":
        return "NET VER 1.1"

    # LIST UPS
    if verb == "LIST" and len(parts) >= 2 and parts[1].upper() == "UPS":
        return f"BEGIN LIST UPS\nUPS {UPS_NAME} \"UGREEN US3000\"\nEND LIST UPS"

    # LIST VAR <upsname>
    if verb == "LIST" and len(parts) >= 3 and parts[1].upper() == "VAR":
        name = parts[2]
        if name != UPS_NAME:
            return "ERR UNKNOWN-UPS"
        ups_vars = state.snapshot()
        if ups_vars is None:
            return "ERR DATA-STALE"
        lines = [f"VAR {name} {k} \"{v}\"" for k, v in sorted(ups_vars.items())]
        return f"BEGIN LIST VAR {name}\n" + "\n".join(lines) + f"\nEND LIST VAR {name}"

    # LIST CMD <upsname>
    if verb == "LIST" and len(parts) >= 3 and parts[1].upper() == "CMD":
        name = parts[2]
        if name != UPS_NAME:
            return "ERR UNKNOWN-UPS"
        return (f"BEGIN LIST CMD {name}\n"
                f"END LIST CMD {name}")

    # GET VAR <upsname> <varname>
    if verb == "GET" and len(parts) >= 4 and parts[1].upper() == "VAR":
        name = parts[2]
        varname = parts[3]
        if name != UPS_NAME:
            return "ERR UNKNOWN-UPS"
        ups_vars = state.snapshot()
        if ups_vars is None:
            return "ERR DATA-STALE"
        val = ups_vars.get(varname)
        if val is None:
            return "ERR VAR-NOT-SUPPORTED"
        return f"VAR {name} {varname} \"{val}\""

    # GET UPSDESC <upsname>
    if verb == "GET" and len(parts) >= 3 and parts[1].upper() == "UPSDESC":
        name = parts[2]
        if name != UPS_NAME:
            return "ERR UNKNOWN-UPS"
        return f"UPSDESC {name} \"UGREEN US3000 UPS\""

    # GET NUMLOGINS <upsname>
    if verb == "GET" and len(parts) >= 3 and parts[1].upper() == "NUMLOGINS":
        return f"NUMLOGINS {parts[2]} 0"

    # USERNAME / PASSWORD (accept anything — no auth needed for read-only)
    if verb in ("USERNAME", "PASSWORD"):
        return "OK"

    # LOGIN <upsname>
    if verb == "LOGIN":
        return "OK"

    # LOGOUT
    if verb == "LOGOUT":
        return "OK Goodbye"

    # STARTTLS — not supported
    if verb == "STARTTLS":
        return "ERR FEATURE-NOT-CONFIGURED"

    return "ERR UNKNOWN-COMMAND"


def run_server(host="0.0.0.0", port=3493):
    """Run the NUT-compatible TCP server."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(10)
    logging.info(f"NUT server listening on {host}:{port}")

    while True:
        try:
            conn, addr = srv.accept()
            t = threading.Thread(target=handle_client, args=(conn, addr), daemon=True)
            t.start()
        except Exception as e:
            logging.error(f"Server error: {e}")


# Entrypoint

def main():
    parser = argparse.ArgumentParser(description="UGREEN US3000 NUT driver daemon")
    parser.add_argument("--hidraw", default=None,
                        help="hidraw device path (auto-detected if omitted)")
    parser.add_argument("--port", type=int, default=3494,
                        help="TCP port for NUT protocol (default: 3494)")
    parser.add_argument("--host", default="0.0.0.0",
                        help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--low-battery", type=int, default=30, metavar="PERCENT",
                        help="Report low battery (LB) at or below this charge "
                             "while on battery (default: 30)")
    parser.add_argument("--capture", metavar="FILE",
                        help="Append every raw report to FILE as timestamped hex")
    parser.add_argument("--debug", action="store_true",
                        help="Enable debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s"
    )

    state.vars["battery.charge.low"] = str(args.low_battery)

    if args.capture:
        global capture
        capture = CaptureLog(args.capture)
        logging.info(f"Capturing raw reports to {args.capture}")

    # Find hidraw device
    hidraw = args.hidraw or find_hidraw()
    if not hidraw:
        logging.error("Could not find UGREEN US3000 hidraw device.")
        logging.error("Make sure usbhid kernel driver is bound:")
        logging.error("  echo '3-6:1.0' > /sys/bus/usb/drivers/usbhid/bind")
        sys.exit(1)

    logging.info(f"Using hidraw device: {hidraw}")

    # Start HID reader thread
    reader = threading.Thread(
        target=hid_reader_loop,
        args=(args.hidraw,),
        daemon=True,
        name="hid-reader"
    )
    reader.start()

    # Run NUT server (blocks)
    run_server(args.host, args.port)


if __name__ == "__main__":
    main()
