# UGREEN US3000 UPS - Custom NUT Driver

Pure Python NUT driver for the UGREEN US3000 UPS on TrueNAS SCALE (tested on DXP4800 Plus). The built-in `usbhid-ups` driver only reports on/battery status for this device; this driver exposes battery voltage, cell voltages, charge %, runtime, load, and input/output voltages.

The US3000 does present standard HID Power Device reports, but most of them are placeholders (see the feature report table below). Its real measurements are in a vendor-defined report, `0x71` on HID page `0xFF00`, which it sends once a second. The driver reads `/dev/hidrawN` directly via `HIDIOCGFEATURE` ioctl and interrupt stream, decodes the proprietary byte map, and serves NUT protocol on a secondary port (default 3494). TrueNAS NUT is configured with `dummy-ups` pointing at `localhost:3494`.

USB: VID `2b89` PID `ffff`. Tested with firmware **V3.3** only, on TrueNAS SCALE 25.10.8 (NUT 2.8.0, Python 3.11).

## Repository Contents

| File | Description |
|------|-------------|
| `ugreen_ups_driver.py` | Python NUT driver - reads HID raw device, serves NUT protocol |
| `install-ugreen-ups.sh` | Installer/uninstaller - idempotent, configures everything via TrueNAS middleware API |
| `tests/` | Unit tests, including real reports captured from the UPS (`tests/fixtures/`) |

The installer generates these files at install time (not committed - contain templated paths):
- `find-and-bind-ups.sh` - locates USB device by VID/PID and binds hidraw
- `patch-driver-list.sh` - bind-mounts a copy of the NUT driver list that includes this UPS
- `ugreen-ups-driver.service` - systemd service unit
- `ugreen-ups-init.sh` - TrueNAS post-init script (re-registers the service and re-mounts the patched driver list on every boot)

---

## USB / HID Architecture

TrueNAS NUT normally claims the device via `usbfs` (libusb). To use `hidraw` instead:

1. Stop `nut-driver@ugreen` (releases the usbfs claim)
2. Bind interface `{USB_DEV}:1.0` to `usbhid` kernel driver
3. `/dev/hidrawN` appears - driver opens it directly

`find-and-bind-ups.sh` handles this at boot, scanning sysfs by VID/PID.

---

## HID Report Byte Map (V3.3 firmware)

Everything in this section comes from captures on one unit and the device's HID report descriptor. The captures are a mains outage in March 2026 and, in December 2026, an hour on mains, a deliberate five-minute mains cut with the recharge that followed, and a rundown from 100% to 40% that ended in an automatic shutdown (`tests/fixtures/` holds excerpts of each). **Confirmed** means it holds across those captures, including the transitions. **Provisional** means it is published on behaviour and plausible values alone. **Unknown** means the bytes vary but have not been decoded.

**Device note:** The US3000 is a DC-only UPS. Input is 12V/19V/20V DC from a power brick. On mains the input is passed through to the output; on battery the output is regulated to 12V.

### Stream Report `0x71`

64 bytes including the report ID, sent once a second (3,600 reports in 3,600 seconds, none missed). All multi-byte fields are big-endian. The layout is the same in every mode.

**`byte[7]` is the status byte.** Only these three values have been seen in about 7,800 reports, including the seconds around each transition:

| `byte[7]` | Mode | NUT `ups.status` |
|-----------|------|-----------------|
| `0x26` | On mains, not charging | `OL` |
| `0x36` | On mains, battery charging | `OL CHRG` |
| `0x21` | On battery (mains lost) | `OB` |

| Bytes | Decode | Published as | Status |
|-------|--------|--------------|--------|
| `[8-13]` | flags | not published - further state bits: `[8]` is `0x70`/`0x71` on mains and `0x00` on battery, `[12]` is `0x60` on mains and `0x20` while charging | Unknown |
| `[16-17]` | u16 mV | `input.voltage` (~18.9V on mains). After a cut it shows the input rail discharging (14.2V, 10.0V, 6.5V ... 0.39V), and that is what is published | Confirmed |
| `[18-19]` | u16 mV | `output.voltage` - 18.8V on mains (passed through), 12.0V on battery | Confirmed |
| `[20-21]` | u16 mA | not published - the output current again on mains, at a scale about 25% higher (`1.257 x [24-25] - 24mA` over 3,600 samples); ~39 on battery | Confirmed, not used |
| `[22-23]` | u16 mV | `battery.voltage` (~16.4V full, 4S Li-ion) | Confirmed |
| `[24-25]` | u16 mA | `output.current`. Output voltage x this is `ups.realpower`; across the December cut it read 45.5W in the minute before and 45.6W in the minute after | Confirmed |
| `[26]` | byte | not published - behaves like a temperature sensor on the discharge path: 32 on mains, climbing a step every minute or so during a discharge (to 36-37) and falling back slowly afterwards | Unknown |
| `[27]` | byte °C | `ups.temperature` - 38-39 on mains, creeping up to 41 while charging; taken to be a board sensor | Provisional |
| `[28]` | byte, W | not published - the firmware's own load figure in watts. On battery it equals output voltage x `[24-25]`; on mains it uses `[20-21]`, so it reads about 25% high and jumps at a cut | Confirmed, not used |
| `[29-30]` | u16 mA | `battery.current`, positive - the charge current: a steady 0.71A while charging, cutting off within a second at 100%; about 0.01A at rest; 0 on battery | Confirmed |
| `[31-32]` | u16 mA | `battery.current`, negative - the discharge current: 0 on mains, about 3.5-3.8A on battery at a 45W load. It rises as the battery voltage sags, which the output current does not | Confirmed |
| `[33-34]` | u16 mV | not published - battery voltage again, about 95mV above `[22-23]` | Confirmed, not used |
| `[35-36]` ... `[41-42]` | u16 mV each | `battery.cell.1.voltage` ... `battery.cell.4.voltage` (~4.10V full) | Confirmed |
| `[43]` | byte % | `battery.charge` - matches feature report `0x06` at every sample | Confirmed |
| `[44]` | byte | not published - always 100 | Unknown |
| `[45]` | byte °C | `battery.temperature` - 30-31 on mains with the room at 25-26°C, drifting up to 32-34 through a discharge and recharge. It follows the cell voltages and charge in the packet | Provisional |
| `[46]` | flags | `ups.alarm` = `"REPLACE BATTERY"`, and `RB` in `ups.status`, when bit 7 is set. The byte is a copy of the PresentStatus byte from feature report `0x01`, updated every second: `0x31` on mains, `0x30` on battery, `0x35` charging. It matched the feature report at all 592 samples compared. The replace-battery bit itself has never been seen set | Confirmed |

Bytes `[30]` and `[31]` were published as `ups.load` by earlier versions. They are halves of the battery current fields `[29-30]` and `[31-32]`.

`battery.current` is `[29-30]` minus `[31-32]`; in 6,399 captured reports the two were never both non-zero. Two checks support the scale. After the December cut the recharge returned 388mAh (0.71A for 33 minutes) against about 417mAh drawn, within 7%. And the step in battery voltage when each current starts or stops gives the same pack resistance, about 100mΩ: 370mV at 3.7A when the cut began, 70mV at 0.71A when charging ended.

Cell voltages sum to ≈ `battery.voltage` (4S pack, confirmed by teardown[1]: 4× SunPower INR18650-3000 NMC in series). `battery.voltage.nominal` = `14` (3.6V/cell × 4) and `battery.capacity` = `3` (Ah; the pack is 3000mAh at 14.4V, 43.2Wh). The UGREEN "12000 mAh" figure is the sum of all four individual cell capacities.

### Computed values

| NUT variable | How | Notes |
|--------------|-----|-------|
| `ups.realpower` | output voltage × output current | Watts |
| `ups.load` | `ups.realpower` ÷ 120W | 120W is the rated output on the device label, published as `ups.realpower.nominal` |
| `battery.runtime` | charge × 26.5Wh ÷ `ups.realpower` | Seconds at the present load; on mains it answers "if the mains failed now". Three discharges at 43-47W delivered 26.1, 26.5 and 27.1Wh per 100% of charge, about 60% of the 43.2Wh nameplate. In the longest, the estimate at the start predicted the time to reach 40% to within 2%. The charge percentage does not fall evenly, so at any moment the estimate can be about 9% out. Not checked below 40% charge or at lighter loads |

### Feature Reports

Meanings are from the HID report descriptor. In normal running the driver reads none of them, because everything it publishes is in the stream. `--capture` records `0x01`, `0x03`, `0x06`, `0x07`, `0x08`, `0x0E`, `0x11` and `0x18` every ten seconds. The driver never writes to the device.

| Report | Field | Observed | Use |
|--------|-------|----------|-----|
| `0x01` | PresentStatus. Byte 1 bits: 0 ACPresent, 1 BelowRemainingCapacityLimit, 2 Charging, 3 CommunicationLost, 4 Discharging, 5 Good, 6 InternalFailure, 7 NeedReplacement. Byte 2 Overload, byte 3 ShutdownImminent | `0x31` on mains, `0x30` on battery, `0x35` charging. ACPresent and Charging are live and agree with stream `byte[7]`. Discharging is always set. The below-limit bit has never been seen set (lowest charge captured: 68%) | Not read; the same byte arrives in the stream as `[46]` |
| `0x06` | `[1]` RemainingCapacity %; `[2-5]` RunTimeToEmpty, LE u32 seconds | Charge matches stream `[43]`. Runtime is 65535 on mains and exactly 9 × charge on battery, whatever the load | Not read; the charge is stream `[43]` |
| `0x07` | `[6]` PercentLoad | Always 1 | Not used |
| `0x08` | RemainingCapacityLimit | 20 | Not used |
| `0x0C` | Capacity information (CapacityMode, DesignCapacity, FullChargeCapacity as single bytes) | not captured | Not used |
| `0x0E` | Output voltage, whole volts | 19 on mains, 12 on battery | Not used |
| `0x11` | Input voltage, whole volts | 20 on mains, 0 on battery | Not used |
| `0x13` | HighVoltageTransfer | 264 - an AC mains threshold left over in the descriptor. Earlier notes took it for battery capacity | Not used |
| `0x03`, `0x18` | Vendor-specific | All zero | Not used |
| `0x09`, `0x0A`, `0xEE`, `0x1F`, `0x99` | Shutdown, startup and reboot delays, beeper control, battery test | Writable controls; never read or written | Not used |

A stock `usbhid-ups` (NUT 2.8.5 with the Arduino subdriver) sees only these standard reports, so it gets status and charge but a load of 1%, voltages in whole volts and no usable runtime.

### Observed behaviour

- **Standby drain.** On mains with a full battery the charge drifts down about 2% an hour with nothing flowing in. The threshold at which it tops up has not been captured.
- **Discharge rate.** About 21 seconds per 1% of charge at a 45W load on average: 100% to 40% took 21 minutes. The rate varies across the range, from 19 seconds per 1% near the top and around 45% to 23 in between. At 40% the battery was at 14.19V with the cells within 12mV of each other.
- **Shutdown and restart.** With the threshold at 40%, upsmon began the shutdown three seconds after the driver raised `OB LB`, and the system journal stopped six seconds after that (other services had been stopped beforehand, so a busy system will take longer). After the power button was pressed, the driver and NUT were running again about a minute into the boot with no intervention.
- **Temperatures over a discharge.** The battery reading rose 8 degrees (29 to 37) across the 21 minutes and the board reading 3 (37 to 40).
- **Charging.** After a cut the UPS goes straight to `OL CHRG` and charges at a constant 0.71A until it stops at 100%; recovering 19% took 33 minutes. The charge percentage climbs unevenly (about 37 seconds per 1% up to 90%, far slower above) although the current does not change.
- **On battery the pack supplies more than the output delivers.** In both discharges 76-79% of the power leaving the battery reached the NAS (in December, 3.8A at 15.6V, 59W, for 47W out). This is part of why the usable energy is well under the nameplate figure.

### Notes
- `ups.status` debounce: 3 consecutive matching reads (~3s) required before publishing a change
- Low battery: no low-battery flag has been identified in the stream, and the one in feature report `0x01` has never been observed, so the driver publishes `OB LB` after 3 consecutive on-battery readings with `battery.charge` at or below `battery.charge.low` (default 30, set with `--low-battery`). This is what triggers a TrueNAS shutdown in `LOWBATT` mode. It was exercised for real in December 2026 with the threshold at 40%: upsmon began the shutdown three seconds after the driver raised `OB LB`. The unit has not been run below 40%.
- `battery.cell.*.voltage` are non-standard NUT variables; published for cell balance monitoring

---

## Driver Design

- Pure Python, no external dependencies beyond stdlib
- hidraw via `HIDIOCGFEATURE` ioctl + `select()`/`read()` for interrupt stream
- NUT protocol on configurable port (default `3494`)
- Auto-detects hidraw by scanning `/sys/class/hidraw/*/device/uevent` for an exact vendor and product ID match (`2B89:FFFF`)
- Every stream report is processed as it arrives (about one a second). Feature reports are not read in normal running
- A reading that fails its range check is withdrawn, not left at its last value. `dummy-ups` in NUT 2.8.0 keeps serving the last value of a withdrawn variable until it restarts, so the driver publishes a real reading wherever it has one (for example `input.voltage` falls to about 0.4V on battery; it is not removed)
- Read-only: the driver only ever issues read requests to the UPS
- Status transitions debounced: 3 consecutive matching reads before publishing
- Device loss (USB unplug, read error) closes the device and reconnects every 5 s, re-detecting the hidraw node each time
- No invented defaults: answers `ERR DATA-STALE` until the first stream report arrives, and again if reports stop for more than 10 s. A report whose status byte is not one of the three known values is logged and does not count, so an unrecognised state shows up as lost communication instead of a frozen status

**Usage:**
```bash
python3 ugreen_ups_driver.py --port 3494
upsc ugreen@localhost:3494   # via TrueNAS NUT relay
```

### Capturing raw reports

`--capture FILE` appends every raw report to `FILE`, one per line, as `UTC time,kind,hex`. `kind` is `stream` for interrupt reports and `feature` for feature reports; the first byte of the hex is the report ID. While capturing, the driver also reads feature reports `0x01`, `0x03`, `0x06`, `0x07`, `0x08`, `0x0E`, `0x11` and `0x18` every ten seconds, which it does not otherwise use.

hidraw allows more than one reader, so a capture can run alongside the installed service on a spare port:

```bash
python3 ugreen_ups_driver.py --host 127.0.0.1 --port 3999 --capture /mnt/tank/system/ugreen-ups/capture.csv
```

The file grows by roughly 13 MB a day, so this is for test sessions and not for leaving on.

---

## TrueNAS Integration

### NUT configuration (managed by TrueNAS - do not edit manually)

`/etc/nut/ups.conf`:
```
[ugreen]
    driver = dummy-ups
    port = ugreen@localhost:3494
    desc = "UGREEN US3000"
```

`/etc/nut/nut.conf`: `MODE=netserver`

### driver.list entry
TrueNAS only accepts a UPS driver listed in `/usr/share/nut/driver.list`, but `/usr` is a read-only ZFS dataset. Instead of editing it (or disabling rootfs protection), `patch-driver-list.sh` copies the stock list into the install path, appends this row, and bind-mounts the copy over the original:
```
"UGREEN"	"ups"	"1"	"US3000"	""	"dummy-ups"
```
Bind mounts do not survive a reboot, so the init script re-runs it on every boot, starting from whatever stock list the current TrueNAS version ships. The row is only checked when UPS settings are saved; the UPS service itself runs without it. This approach comes from [sslees's fork](https://github.com/sslees/ugreen-ups-driver).

### What the TrueNAS graphs show
TrueNAS draws its UPS graphs from netdata's NUT collector, which reads a fixed set of variables:

| TrueNAS graph | Reads | With this driver |
|---------------|-------|------------------|
| UPS Charging | `battery.charge` | Charge % |
| UPS Runtime | `battery.runtime` | The computed estimate, on mains as well as on battery |
| UPS Voltage | `battery.voltage`, `input.voltage`, `output.voltage` | All three |
| UPS Input Load | `ups.load` | Load as a percentage of 120W |
| UPS Temperature | `ups.temperature` | The board sensor (provisional) |
| UPS Input Current | `input.current.nominal` only | Always zero. The graph plots a rated current, not a measured one, and the driver publishes no rating |
| UPS Input Frequency | `input.frequency` | Always zero; the UPS is DC |

`output.current`, `battery.current`, `ups.realpower`, `battery.temperature` and the cell voltages are served by NUT (`upsc ugreen@localhost`) but TrueNAS has no graph for them.

### Middleware API reference
```bash
# Configure UPS (install)
midclt call ups.update '{"driver": "dummy-ups$US3000", "port": "ugreen@localhost:3494", ...}'

# Revert UPS config to factory defaults (uninstall)
# Must use SLAVE mode - driver field is required when mode=MASTER, causing validation failure
midclt call ups.update '{
    "mode": "SLAVE",
    "remotehost": "localhost",
    "driver": "",
    "port": "",
    "identifier": "ups",
    "description": "",
    "monpwd": "fixmepass",
    "monuser": "upsmon",
    "shutdown": "LOWBATT",
    "shutdowntimer": 30,
    "hostsync": 15,
    "powerdown": false,
    "rmonitor": false,
    "options": "",
    "optionsupsd": "",
    "extrausers": ""
}'

# Get numeric service ID (required for enable/disable)
midclt call service.query '[]' | python3 -c "
import sys, json
for s in json.load(sys.stdin):
    if s.get('service') == 'ups': print(s['id']); break"

# Enable start on boot (use numeric ID, not name)
midclt call service.update '14' '{"enable": true}'

# Start / stop
midclt call service.start '"ups"' '{}'
midclt call service.stop '"ups"' '{}'

# Register init script
midclt call initshutdownscript.create '{"type": "SCRIPT", "script": "/path/to/script.sh", "when": "POSTINIT", "enabled": true, "comment": "..."}'

# Query init scripts
midclt call initshutdownscript.query '[["script", "=", "/path/to/script.sh"]]'

# Delete init script
midclt call initshutdownscript.delete '42'
```

---

## Installation

```bash
# Clone repo, then from the repo directory:
chmod +x install-ugreen-ups.sh
./install-ugreen-ups.sh install [/mnt/tank/system/ugreen-ups]

# Uninstall (reverts to OEM usbhid-ups, stops UPS service)
./install-ugreen-ups.sh uninstall [/mnt/tank/system/ugreen-ups]
```

Install refuses a path unless it, and every directory above it, is owned by root and not writable by group or others: root runs the scripts stored there at every boot, so nobody else may be able to replace them. A path that goes through a symlink is refused too, because the link could be pointed elsewhere afterwards. The check reads the permission bits only. Those cover POSIX ACLs (the group bits are the ACL mask) but not NFSv4 ACLs, so on a dataset whose ACL type is NFSv4, check its ACL yourself.

Uninstall refuses any path that is not a plain directory inside a pool under `/mnt`. It deletes only the files the installer created and removes the directory only if nothing else is left in it.

To upgrade an existing installation to a newer driver, replace the one file and restart the service. The TrueNAS UPS configuration is not touched, and UPS monitoring is interrupted for about five seconds:
```bash
install -o root -g root -m 755 ugreen_ups_driver.py /mnt/tank/system/ugreen-ups/ugreen_ups_driver.py
systemctl restart ugreen-ups-driver
```
Re-running `install` also upgrades in place (it leaves the UPS configuration alone when it already points at this driver) and additionally refreshes the service unit and the helper scripts.

The installer:
1. Copies driver files to install path (must be under `/mnt`, and not on a passphrase-encrypted dataset - those are locked at boot, so the driver would not start until unlocked by hand)
2. Writes `find-and-bind-ups.sh`, systemd service, and init script (all path-templated)
3. Bind-mounts a patched copy of `/usr/share/nut/driver.list` with the `dummy-ups` entry (the read-only system dataset is never modified)
4. Generates a random upsmon password (stored at `$INSTALL_PATH/.upsmon-password`, mode 600)
5. Configures TrueNAS UPS service via `midclt` (left unchanged if it already points at this driver, so re-running `install` upgrades in place)
6. Enables start-on-boot via numeric service ID
7. Registers init script with TrueNAS post-init system
8. Runs init script immediately to bring the driver up, then starts the TrueNAS UPS service (the NUT config files are written beforehand, so NUT's relay finds the driver already listening)

---

## Verification

```bash
systemctl status ugreen-ups-driver
upsc ugreen@localhost:3494
journalctl -u ugreen-ups-driver -f
```

Expected example output from `upsc` (on mains):
```
battery.capacity: 3
battery.cell.1.voltage: 4.099
battery.cell.2.voltage: 4.099
battery.cell.3.voltage: 4.097
battery.cell.4.voltage: 4.094
battery.charge: 96
battery.charge.low: 30
battery.current: 0.013
battery.runtime: 2010
battery.temperature: 30
battery.voltage: 16.395
battery.voltage.nominal: 14
input.voltage: 18.895
output.current: 2.423
output.voltage: 18.799
output.voltage.nominal: 12
ups.load: 38
ups.realpower: 46
ups.realpower.nominal: 120
ups.status: OL
ups.temperature: 39
```

On battery `input.voltage` falls to about 0.4, `output.voltage` reads about 12.000, `battery.current` goes negative (about -3.5) and `ups.status` is `OB`, or `OB LB` once the charge is at or below `battery.charge.low`.

---

## Tests

The tests need no hardware and nothing beyond Python and bash:

```bash
python3 -m unittest discover -s tests -t .
```

They cover the stream decoder, the reader loop, the protocol server and the installer's own functions (with `mount`, `umount`, `findmnt` and `zfs` stubbed out). On TrueNAS `/tmp` is mounted `noexec`, which stops the installer tests running their stub scripts, so point the temporary directory somewhere that allows it:

```bash
TMPDIR=/run/user/$(id -u) python3 -m unittest discover -s tests -t .
```

---

## Pending / Known Issues

1. **Runtime estimate is calibrated on one unit** - the 26.5Wh figure behind `battery.runtime` comes from three discharges at 43-47W. It has not been checked below 40% charge, at lighter loads, or on a second unit.
2. **Behaviour below 40% is unknown** - no capture goes lower, so the device's own low-battery flag (threshold 20%) and whatever the UPS does as it runs out have never been observed. The driver's `OB LB` comes from the charge level alone, and its default threshold of 30% is 10% below anything tested.
3. **After a UPS-triggered shutdown the NAS stays off** - the UPS keeps its output live, so the NAS does not see power return when the mains comes back. In the December 2026 rundown it had to be started with its power button.
4. **`output.voltage.nominal`** - set to `12`, which is the output on battery. On mains the output follows the input (about 19V with a 19V brick).
5. **Temperatures are provisional** - `ups.temperature` (`[27]`) and `battery.temperature` (`[45]`) behave like temperature sensors and read plausible values. With a fan on the unit and the load steady at 45W, both fell below their resting values within 20 minutes (battery 32 -> 29, board 40 -> 37, against 30-31 and 39 at rest), and over a 21-minute discharge the battery reading rose 8 degrees and the board reading 3. The recovery after the fan stopped was not recorded, neither has been checked against a thermometer, and which part of the UPS each one measures is inferred from how it responds to discharging and charging. The device has no frequency to report (it is DC in, DC out).
6. **Undecoded bytes** - `[8-13]`, `[26]`, `[44]` in the table above.
7. **driver.list numeric ID** - `service.update` requires numeric ID which may differ between TrueNAS instances; installer looks this up dynamically but assumes the ID is stable across reboots (appears to be true in practice)

---

## Disclaimer

This software is provided as-is for experimental use. The author accepts no responsibility for any damage to hardware, data loss, or system instability resulting from its use. Use at your own risk!

---

## Acknowledgements

- **GohToh** showed by load-step testing that byte `[30]` does not track load and that the value at `[16-17]` is not a usable runtime, and proposed computing load and runtime from measured voltage and current ([PR #1](https://github.com/meestaben/ugreen-ups-driver/pull/1)).
- **sslees** contributed the bind-mounted driver list that makes installation work with a read-only `/usr`, the encrypted-dataset check, the clearing of readings left over from another power mode, and the 40% low-battery default ([fork](https://github.com/sslees/ugreen-ups-driver)).
- **ChargerLAB**'s teardown[1] identified the cells, the fuel gauge and the power stages.
- Upstream NUT issues [#2987](https://github.com/networkupstools/nut/issues/2987) and [#3281](https://github.com/networkupstools/nut/issues/3281) record what a stock `usbhid-ups` gets from this UPS.

---

[1] Credit: https://www.chargerlab.com/teardown-of-ugreen-120w-dc-ups-us3000/