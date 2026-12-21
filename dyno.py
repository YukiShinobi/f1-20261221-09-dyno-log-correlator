"""Reconstruct an offline bench capture using matched clock pulses."""
import argparse
from bisect import bisect_left, bisect_right
import csv
from fractions import Fraction
from hashlib import sha256
import io
import json
from pathlib import Path
import re


def read(raw, header):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    fields = header.split()
    if next(reader, None) != fields:
        raise ValueError("expected " + ",".join(fields))
    for row in reader:
        if len(row) != len(fields):
            raise ValueError(f"wrong width on line {reader.line_num}")
        yield row


def number(value, high=10**12):
    if not re.fullmatch("[0-9]{1,13}", value) or int(value) > high:
        raise ValueError(f"expected whole number in 0..{high}")
    return int(value)


def identifier(value):
    if not re.fullmatch("[A-Za-z0-9_-]{1,40}", value):
        raise ValueError("invalid run or alarm ID")
    return value


class Clock:
    def __init__(self, raw):
        self.pulses = [(number(b), number(c)) for b, c in read(raw, "bench_ms control_ms")]
        if len(self.pulses) < 2 or any(b >= d or c >= e for (b, c), (d, e)
                                      in zip(self.pulses, self.pulses[1:])):
            raise ValueError("need at least two strictly increasing pulse pairs")
        self.bench = [b for b, _ in self.pulses]

    def align(self, tick):
        if not self.bench[0] <= tick <= self.bench[-1]:
            raise ValueError("alarm outside clock coverage")
        i = max(1, bisect_left(self.bench, tick))
        (b, c), (d, e) = self.pulses[i - 1:i + 1]
        return c + Fraction((tick - b) * (e - c), d - b)


def commands(raw):
    attempts, events = [], []
    current = None
    finished = set()
    for time, run, action, rpm in read(raw, "control_ms run command rpm"):
        t = number(time)
        identifier(run)
        if events and t <= events[-1]["ms"]:
            raise ValueError("commands must be strictly ordered")
        if action not in ("start", "set", "trip", "stop"):
            raise ValueError("unknown command")
        if action == "start":
            if current or run in finished:
                raise ValueError("overlap or reuse of a completed run")
            current = dict(run=run, start_ms=t, end_ms=None, outcome="open", targets=[])
            attempts.append(current)
        if not current or current["run"] != run:
            raise ValueError("command outside its running attempt")
        event = dict(ms=t, run=run, command=action)
        if action in ("start", "set"):
            event["rpm"] = number(rpm, 100000)
            current["targets"].append(event)
        else:
            if rpm:
                raise ValueError("terminal command cannot set RPM")
            current.update(end_ms=t, outcome=action)
            if action == "stop":
                finished.add(run)
            current = None
        events.append(event)
    if not attempts:
        raise ValueError("no run recorded")
    return attempts, events


def alarms(raw, clock):
    active, episodes, events, anomalies = {}, [], [], []
    previous = -1
    for tick, code, action in read(raw, "bench_ms code event"):
        tick = number(tick)
        identifier(code)
        if tick < previous or action not in ("raise", "clear"):
            raise ValueError("expected ordered raise/clear events")
        previous = tick
        t = clock.align(tick)
        event = dict(ms=t, bench_ms=tick, code=code, event=action)
        events.append(event)
        if action == "raise" and code not in active:
            active[code] = dict(code=code, raised_ms=t, cleared_ms=None, duration_ms=None)
            episodes.append(active[code])
        elif action == "clear" and code in active:
            item = active.pop(code)
            item.update(cleared_ms=t, duration_ms=t - item["raised_ms"])
        else:
            anomalies.append(dict(**event, reason="repeat" if action == "raise" else "orphan"))
    return episodes, events, anomalies


def reconstruct(inputs, *, context_ms=200, trip=None):
    if type(context_ms) is not int or context_ms < 0:
        raise ValueError("context_ms must be nonnegative")
    clock = Clock(inputs["anchors"])
    attempts, controls = commands(inputs["commands"])
    episodes, edges, anomalies = alarms(inputs["alarms"], clock)
    starts = [a["start_ms"] for a in attempts]
    target_times = [[v["ms"] for v in a["targets"]] for a in attempts]
    for ep in episodes:
        t = ep["raised_ms"]
        i = bisect_right(starts, t) - 1
        ep.update(run=None, target=None)
        if i >= 0 and (attempts[i]["end_ms"] is None or t < attempts[i]["end_ms"]):
            a = attempts[i]
            j = bisect_right(target_times[i], t) - 1
            target = a["targets"][j]
            ep.update(run=a["run"], target=dict(rpm=target["rpm"], age_ms=t - target["ms"]))

    timeline = sorted(controls + edges, key=lambda e: e["ms"])
    ticks = [e["ms"] for e in timeline]
    trips, history, totals = [], {}, {}
    for a in attempts:
        run, start, end = a["run"], a["start_ms"], a["end_ms"]
        stats = totals.setdefault(run, dict(closed_running_ms=0, restart_wait_ms=0, restarts=0))
        if run in history:
            prior = history[run]
            prior["restart_ms"] = start
            stats["restart_wait_ms"] += start - prior["ms"]
            stats["restarts"] += 1
        if end is not None:
            stats["closed_running_ms"] += end - start
        stats["state"] = a["outcome"]
        if a["outcome"] != "trip":
            continue
        covered = clock.pulses[0][1] <= end <= clock.pulses[-1][1]
        item = dict(id=len(trips) + 1, ms=end, run=run, restart_ms=None,
                    alarms_at_trip=[] if covered else None)
        history[run] = item
        trips.append(item)
    # Only visit trips inside each episode, including ambiguous edge ties.
    trip_times = [item["ms"] for item in trips]
    for ep in episodes:
        onset, clear = ep["raised_ms"], ep["cleared_ms"]
        low = bisect_left(trip_times, onset)
        high = bisect_right(trip_times, clear) if clear is not None else len(trips)
        for item in trips[low:high]:
            end = item["ms"]
            if item["alarms_at_trip"] is not None:
                start = starts[bisect_right(starts, end) - 1]
                item["alarms_at_trip"].append(dict(
                    code=ep["code"], lead_ms=end - onset,
                    preexisting=onset < start, boundary=end in (onset, clear)))
    if trip is not None:
        if type(trip) is not int or not 1 <= trip <= len(trips):
            raise ValueError("unknown trip number")
        center = trips[trip - 1]["ms"]
        timeline = [dict(**event, offset_ms=event["ms"] - center) for event in
                    timeline[bisect_left(ticks, center - context_ms):bisect_right(ticks, center + context_ms)]]
    return dict(sha256={k: sha256(v).hexdigest() for k, v in inputs.items()},
                pulses=clock.pulses, attempts=attempts, totals=totals, trips=trips,
                episodes=episodes, anomalies=anomalies, timeline=timeline,
                focus=None if trip is None else dict(trip=trip, context_ms=context_ms))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("commands", "alarms", "anchors"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--trip", type=int)
    parser.add_argument("--context-ms", type=int, default=200)
    args = parser.parse_args()
    try:
        report = reconstruct({k: getattr(args, k).read_bytes() for k in
                              ("commands", "alarms", "anchors")},
                             context_ms=args.context_ms, trip=args.trip)
        print(json.dumps(report, indent=2, default=float))
    except (ValueError, OSError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
