from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys
import unittest

from dyno import Clock, reconstruct


def files(**changes):
    data = {k: Path(k + ".csv").read_bytes() for k in ("commands", "alarms", "anchors")}
    for name, rows in changes.items():
        data[name] = data[name].splitlines()[0] + b"\n" + rows.encode()
    return data


class Reconstruction(unittest.TestCase):
    def test_clock_changes_rate(self):
        clock = Clock(files()["anchors"])
        self.assertEqual([clock.align(t) for t in (500, 1000, 1500, 2010, 2520)],
                         [0, 500, 1000, 1500, 2000])
        self.assertEqual(clock.align(1501), 1000 + Fraction(50, 51))

    def test_no_extrapolation_or_reverse_clock(self):
        for rows in ("0,1", "0,1\n1,1", "0,1\n0,2", "0,2\n1,0"):
            with self.assertRaises(ValueError):
                Clock(files(anchors=rows)["anchors"])
        with self.assertRaises(ValueError):
            reconstruct(files(alarms="499,A,raise"))

    def test_restarts(self):
        r = reconstruct(files())
        self.assertEqual(r["totals"]["A"], dict(closed_running_ms=550, restart_wait_ms=250,
                                                 restarts=1, state="stop"))
        self.assertEqual([t["restart_ms"] for t in r["trips"]], [750, None])

    def test_multiple_restarts_and_open_tail(self):
        r = reconstruct(files(commands="1,A,start,1\n2,A,trip,\n3,A,start,2\n4,A,trip,\n9,A,start,1"))
        self.assertEqual(r["totals"]["A"], dict(closed_running_ms=2, restart_wait_ms=6,
                                                 restarts=2, state="open"))

    def test_illegal_transitions(self):
        for rows in ("1,A,set,5", "1,A,start,3\n2,B,stop,", "1,A,start,2\n2,B,start,3",
                     "1,A,start,2\n2,A,stop,\n3,A,start,2", "1,A,start,4\n1,A,trip,",
                     "1,A,start,4\n2,A,trip,3", "1,A,start,-2"):
            with self.assertRaises(ValueError):
                reconstruct(files(commands=rows))

    def test_episode_preserves_first_edge_and_flags_orphan(self):
        r = reconstruct(files(alarms="500,X,clear\n501,X,raise\n503,X,raise\n504,X,clear\n508,X,raise"))
        self.assertEqual([a["reason"] for a in r["anomalies"]], ["orphan", "repeat"])
        self.assertEqual([e["duration_ms"] for e in r["episodes"]], [3, None])

    def test_setpoint_context_never_leaks_between_runs(self):
        r = reconstruct(files(alarms="849,X,raise\n850,Y,raise\n1000,Z,raise\n1251,U,raise"))
        self.assertEqual([e["target"] for e in r["episodes"]],
                         [dict(rpm=3000, age_ms=249), dict(rpm=5500, age_ms=0), None,
                          dict(rpm=2500, age_ms=1)])

    def test_trip_edges_and_late_alarms(self):
        first, second = reconstruct(files())["trips"]
        self.assertEqual(first["alarms_at_trip"], [
            dict(code="COOLANT", lead_ms=120, preexisting=False, boundary=False),
            dict(code="VIBRATION", lead_ms=0, preexisting=False, boundary=True)])
        self.assertEqual(second["alarms_at_trip"], [])

    def test_preexisting_and_clear_tie(self):
        r = reconstruct(files(alarms="510,X,raise\n1000,X,clear"))
        alarm = r["trips"][0]["alarms_at_trip"][0]
        self.assertTrue(alarm["preexisting"] and alarm["boundary"])
        self.assertEqual(r["trips"][1]["alarms_at_trip"], [])

    def test_uncovered_trip(self):
        r = reconstruct(files(anchors="500,0\n1500,1000", alarms="800,X,raise"))
        self.assertIsNone(r["trips"][1]["alarms_at_trip"])

    def test_window_keeps_both_sources_on_tie(self):
        r = reconstruct(files(), trip=1, context_ms=50)
        self.assertEqual([e["offset_ms"] for e in r["timeline"]], [-50, 0, 0, 50])
        with self.assertRaises(ValueError):
            reconstruct(files(), trip=3)

    def test_cli(self):
        result = subprocess.check_output([sys.executable, "dyno.py", "commands.csv",
                                         "alarms.csv", "anchors.csv", "--trip", "2"])
        r = json.loads(result)
        self.assertAlmostEqual(r["timeline"][-1]["offset_ms"], 30.392157, places=5)
        self.assertEqual(len(r["sha256"]), 3)
