#!/usr/bin/env python3
"""
ugreen_ups_driver.py — NUT-compatible driver daemon for UGREEN US3000 UPS

Reads HID feature/interrupt reports directly via hidraw and exposes
UPS data over a TCP socket in NUT server protocol format.

Confirmed working with: UGREEN US3000, firmware V3.3, TrueNAS SCALE, NUT 2.8.0.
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
Derived from live HID capture analysis (OL/OB/OL CHRG transition data).
Confidence levels: PROBABLE = very likely correct based on observed data; PLAUSIBLE = value in
expected range but not cross-verified; UNCERTAIN = unresolved or unclear.

byte[7] — mode indicator (PROBABLE):
    0x26 = OL           steady on mains, battery full
    0x36 = OL CHRG      on mains, battery actively charging
    0x21 = OB           on battery (mains lost)

Fields present in ALL modes (PROBABLE unless noted):

    [22-23]  BE u16 / 1000      battery.voltage       (~16.4V full, 4S Li-ion)
    [28]     UNKNOWN             not published           (oscillates ~23↔55 on ~15 min
                                                        cycle with transient spikes;
                                                        likely charger duty cycle or
                                                        state, not temperature)
    [35-36]  BE u16 / 1000 mV  battery.cell.1.voltage (~4108mV full, ~3950mV depleted)
    [37-38]  BE u16 / 1000 mV  battery.cell.2.voltage
    [39-40]  BE u16 / 1000 mV  battery.cell.3.voltage
    [41-42]  BE u16 / 1000 mV  battery.cell.4.voltage
    [43]     raw byte %         battery.charge         (100→99→98... on discharge)
    [45]     UNKNOWN             not published           (raw ~29-34; suspected ambient
                                                        sensor but no variation across
                                                        tests — not confirmed)
    [46]     UNKNOWN             not published           (raw constant ~49; no variation
                                                        observed — not a live sensor)

    NOTE: Cell voltages sum to ≈ battery.voltage in both OL and OB, confirming
    a 4S pack. Hardware: 4× SunPower INR18650-3000 (NMC, 3000mAh each) in series.

    NOTE: battery.voltage.nominal = "14" (3.6V/cell × 4 = 14.4V rounded; per
    teardown). battery.capacity = "43" Wh (3000mAh pack × 14.4V = 43.2Wh).
    The UGREEN "12000mAh" marketing figure incorrectly sums 4 × 3000mAh.

OL mode (0x26) additional fields:

    [16-17]  BE u16 / 1000      (DC input voltage ~18.89V; second measurement point
                                  ~90-100mV above [18-19]; not published)
    [18-19]  BE u16 / 1000      input.voltage          (PROBABLE: ~18.8V DC from 19V brick)
    [24-25]  BE u16 / 1000      input.current          (PLAUSIBLE: ~2.3A; 19V × 2.3A ≈ 43W)
    [30]     raw byte %         ups.load               (PROBABLE: ~11-15% at idle NAS)

OL CHRG mode (0x36) additional fields:

    [16-17]  BE u16 / 1000      (DC input voltage ~18.87V; NOT battery.runtime —
                                  previously misidentified; not published)
    [18-19]  BE u16 / 1000      input.voltage          (assumed same as OL)
    [24-25]  BE u16 / 1000      input.current          (assumed same as OL)
    [30]     raw byte %         ups.load               (PROBABLE: ~11% at OB→OL_CHRG;
                                                        NOTE: [29-30] as BE u16 = ~710 =
                                                        charge current mA when [29]>0)

OB mode (0x21) additional fields:

    [16-17]  BE u16 seconds     battery.runtime        (PROBABLE: BMS runtime estimate;
                                                         starts high (~11000s) then rapidly
                                                         converges as BMS learns actual load;
                                                         settled value ~383-390s observed
                                                         after 12 min discharge test)
    [18-19]  BE u16 / 1000      output.voltage         (PROBABLE: ~12.0V DC regulated
                                                         output to NAS; different physical
                                                         node from OL input.voltage)
    [24-25]  BE u16 / 1000      battery.current        (PLAUSIBLE: 3.5-3.7A discharge;
                                                         ~57W at 16V matches idle NAS)
    [31]     raw byte %         ups.load               (PLAUSIBLE: 14% at idle NAS in OB;
                                                         firmware shifts field from [30]
                                                         to [31] in OB mode)

Feature report map:
    0x01          ups.alarm          (PresentStatus register; bit 7 = NeedReplacement →
                                      published as ups.alarm "REPLACE BATTERY" when set)
    0x06 [1]      battery.charge     (0-100% SOC from BMS; fallback/cross-check
                                      alongside stream byte [43])
    0x06 [2-5] LE battery.runtime    (RunTimeToEmpty, seconds LE u32; 0xFFFFFFFF or
                                      0xFFFF = N/A (on mains); may lag stream [16-17]
                                      during OB - device returns 16-bit 0xFFFF sentinel)
    0x09          DelayBeforeShutdown (returns 0xFFFFFFFF when no shutdown scheduled;
                                      previously misidentified as RunTimeToEmpty — not used)
    0x0C          status block       (NOT used — stream byte[7] is authoritative)
    0x13 [1-2] LE battery.capacity   (encoding unknown; raw × 4 gives ~1056Wh which
                                      is ~24× the actual 43.2Wh — not used;
                                      battery.capacity hardcoded to 43Wh from teardown)
    0x22          vendor-specific    (FF.004d; value 20 = RemainingCapacityLimit threshold;
                                      not temperature — not used)
    0x11          disabled           (returns fixed nominal value, not live)
"""

import os
import sys
import fcntl
import struct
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
DRIVER_VER    = "0.1"

NOMINAL_POWER_W = 120  # rated output, from the device label (12V 10A, 120W max)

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
            "battery.charge.low":      "40",   # overridden by --low-battery
            "battery.voltage.nominal": "14",   # 4S Li-ion nominal — 4× INR18650-3000 in series, 3.6V/cell × 4 = 14.4V
            "output.voltage.nominal":  "12",   # DC output to NAS (confirmed label on device)
            "ups.realpower.nominal":   str(NOMINAL_POWER_W),
            "battery.capacity":        "43",   # Wh — 4× INR18650-3000 in series = 3000mAh pack at 14.4V = 43.2Wh
                                               # ("12000mAh" is marketing sum of 4 cells; report 0x13 encoding unknown)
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

# Feature reports read only while capturing, to help settle the byte map.
# Meanings are from the HID report descriptor: 0x03 charger/converter status,
# 0x07 [6] PercentLoad, 0x08 RemainingCapacityLimit, 0x0E output voltage,
# 0x11 input voltage, 0x18 five 16-bit vendor values.
CAPTURE_EXTRA_FEATURES = (0x03, 0x07, 0x08, 0x0E, 0x11, 0x18)


# HID reader

def find_hidraw():
    """Find the hidraw node for VID:2b89 PID:ffff"""
    base = "/sys/class/hidraw"
    if not os.path.exists(base):
        return None
    for node in sorted(os.listdir(base)):
        uevent = os.path.join(base, node, "device", "uevent")
        try:
            with open(uevent) as f:
                content = f.read().upper()
            # Handle both short (2B89:FFFF) and zero-padded (00002B89:0000FFFF) formats
            if ("2B89" in content and "FFFF" in content and
                    ("US3000" in content or "HID_ID" in content)):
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


def decode_status(fd):
    """Read feature reports and decode into UPS variables."""
    updates = {}

    # Report 0x01: PresentStatus register
    # bit 7 = NeedReplacement → published as ups.alarm when set
    r = get_feature_report(fd, 0x01)
    if r:
        if (r[1] >> 7) & 1:
            updates["ups.alarm"] = "REPLACE BATTERY"
        else:
            updates["ups.alarm"] = None

    # Report 0x06: RemainingCapacity [1] and RunTimeToEmpty [2-5]
    # [1] = 0-100% SOC — fallback/cross-check alongside stream byte [43]
    # [2-5] = RunTimeToEmpty LE u32 seconds; 0xFFFFFFFF = N/A (on mains)
    r = get_feature_report(fd, 0x06)
    if r:
        if r[1] <= 100:
            updates["battery.charge"] = str(r[1])
        rte = struct.unpack_from('<I', r, 2)[0]
        # 0xFFFFFFFF = N/A (32-bit sentinel); 0xFFFF = N/A (16-bit sentinel
        # returned by this device when on mains, zero-padded to 4 bytes)
        if rte not in (0xFFFF, 0xFFFFFFFF):
            updates["battery.runtime"] = str(rte)

    # Report 0x0C: AC/status block
    # Status is determined solely from stream byte[7] to avoid oscillation.
    # Deliberately not reading ups.status here.

    # Report 0x13: DesignCapacity (16-bit LE)
    # Encoding unknown — raw × 4 gives 1056 Wh (~24× actual capacity). Not used;
    # battery.capacity is hardcoded from teardown spec.

    # Report 0x22: Vendor-specific FF.004d
    # Value 20 = RemainingCapacityLimit threshold, not temperature. Not used.

    # Report 0x11: Output voltage
    # Disabled: returns a fixed nominal value, not a live reading.

    return updates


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

    The packet layout changes between operating modes. byte[7] is the
    authoritative mode indicator — see module docstring for the full byte
    map with confidence annotations. PROBABLE by live capture, V3.3 firmware.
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

    # -------------------------------------------------------------------------
    # Fields PROBABLE present in ALL modes
    # -------------------------------------------------------------------------

    # battery.voltage: [22-23] BE u16 / 1000  (PROBABLE)
    batt_v_raw = (data[22] << 8) | data[23]
    if 13000 < batt_v_raw < 18000:
        updates["battery.voltage"] = f"{batt_v_raw / 1000.0:.3f}"

    # battery.charge: byte [43] raw %  (PROBABLE: countdown from 100% on discharge)
    charge = data[43]
    if 0 <= charge <= 100:
        updates["battery.charge"] = str(charge)

    # Cell voltages: [35-36],[37-38],[39-40],[41-42] BE u16 / 1000 mV  (PROBABLE)
    # Present in both OL and OB; sum ≈ battery.voltage confirming 4S pack.
    # These are non-standard NUT variables but useful for cell balance monitoring.
    cell_valid = True
    cell_mv = []
    for idx in [35, 37, 39, 41]:
        mv = (data[idx] << 8) | data[idx + 1]
        if not (3000 < mv < 4500):
            cell_valid = False
            break
        cell_mv.append(mv)
    if cell_valid:
        for i, mv in enumerate(cell_mv, 1):
            updates[f"battery.cell.{i}.voltage"] = f"{mv / 1000.0:.3f}"

    # -------------------------------------------------------------------------
    # Voltages. Same fields in every mode (confirmed by a mains-cut capture,
    # 2026-12-03). A value that is absent or implausible is withdrawn (None).
    # -------------------------------------------------------------------------

    # input.voltage: [16-17] BE u16 mV, the DC input from the power brick
    # (~18.9V). After mains is lost this field shows the dead input rail
    # discharging (14V -> 0.4V within a minute), so it is published on mains only.
    in_mv = (data[16] << 8) | data[17]
    if mode in (0x26, 0x36) and 8000 < in_mv < 25000:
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
    # for load %, are halves of the 16-bit fields [29-30] and [31-32].
    out_ma = (data[24] << 8) | data[25]
    if 0 < out_ma < 20000:
        updates["output.current"] = f"{out_ma / 1000.0:.3f}"
    else:
        updates["output.current"] = None

    # ups.realpower (W) and ups.load (% of the 120W rating)
    if updates["output.voltage"] is not None and updates["output.current"] is not None:
        power_w = out_mv * out_ma / 1e6
        updates["ups.realpower"] = str(round(power_w))
        updates["ups.load"] = str(round(power_w / NOMINAL_POWER_W * 100))
    else:
        updates["ups.realpower"] = None
        updates["ups.load"] = None

    # -------------------------------------------------------------------------
    # Mode-specific fields
    # -------------------------------------------------------------------------

    if mode in (0x26, 0x36):
        # OL / OL CHRG — on mains

        # Clear stale battery.runtime from any previous OB mode.
        updates["battery.runtime"] = None

    elif mode == 0x21:
        # OB — on battery

        # Withdrawn unless set again below, so a value that fails its range
        # check cannot linger
        updates["battery.runtime"] = None

        # battery.runtime: [16-17] BE u16 seconds  (PROBABLE: countdown
        # observed from ~7600s, rapidly settling as BMS re-estimates)
        runtime_raw = (data[16] << 8) | data[17]
        if runtime_raw > 0:
            updates["battery.runtime"] = str(runtime_raw)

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

        # Poll feature reports every ~10 seconds
        now = time.monotonic()
        if now >= next_feature_poll:
            publish(decode_status(fd))
            if capture:
                for report_id in CAPTURE_EXTRA_FEATURES:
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
    parser.add_argument("--low-battery", type=int, default=40, metavar="PERCENT",
                        help="Report low battery (LB) at or below this charge "
                             "while on battery (default: 40)")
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
