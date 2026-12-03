"""Real reports recorded from one US3000, for tests. Times are UTC.

mains-cut-2026-12-03.csv        the seconds around a deliberate mains cut
                                (14:51:45) and the restore five minutes later
                                (14:56:59), one report a second
charge-complete-2026-12-03.csv  the seconds around the end of the recharge that
                                followed (15:29:47)
low-battery-shutdown-2026-12-03.csv
                                the last 40 seconds of a rundown to 40% charge,
                                ending when the NAS shut itself down. The
                                low-battery threshold was 40% that day; the
                                charge reached it at 16:29:16
mains-outage-2026-03-12.csv     a whole earlier outage, one report every ten
                                seconds: mains, 12 minutes on battery from
                                16:02:37, then charging from 16:14:43
"""
import csv
import os

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def stream_reports(name="mains-cut-2026-12-03.csv"):
    """[(timestamp, report bytes)] for every stream report in the capture, in order."""
    with open(os.path.join(FIXTURES, name)) as f:
        return [(stamp, bytes.fromhex(hexdata)) for stamp, kind, hexdata in csv.reader(f) if kind == "stream"]


def stream_report_at(stamp_prefix, name="mains-cut-2026-12-03.csv"):
    """The one stream report whose timestamp starts with stamp_prefix."""
    matches = [report for stamp, report in stream_reports(name) if stamp.startswith(stamp_prefix)]
    assert len(matches) == 1, (stamp_prefix, len(matches))
    return matches[0]
