"""Real reports recorded from a US3000 with --capture, for tests.

mains-cut-2026-12-03.csv covers the seconds around a deliberate mains cut
(14:51:45 UTC) and the restore five minutes later (14:56:59 UTC).
"""
import csv
import os

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def stream_reports(name="mains-cut-2026-12-03.csv"):
    """[(timestamp, report bytes)] for every stream report in the capture, in order."""
    with open(os.path.join(FIXTURES, name)) as f:
        return [(stamp, bytes.fromhex(hexdata)) for stamp, kind, hexdata in csv.reader(f) if kind == "stream"]


def stream_report_at(stamp_prefix):
    """The one stream report whose timestamp starts with stamp_prefix."""
    matches = [report for stamp, report in stream_reports() if stamp.startswith(stamp_prefix)]
    assert len(matches) == 1, (stamp_prefix, len(matches))
    return matches[0]
