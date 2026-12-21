# Dyno log correlator

Which alarm was already present when the bench tripped? In this synthetic run, coolant crossed the threshold 120 ms earlier. Vibration appeared at the trip timestamp. The clocks cannot tell us which of those two events came first.

![Run A. The target changes at 350 ms, coolant rises at 380, the trip occurs at 500 and the run resumes at 750.](trip.svg)

## Inspect a trip

Run locally with Python 3.10+ and the standard library.

```sh
python dyno.py commands.csv alarms.csv anchors.csv --trip 1 --context-ms 150
python dyno.py commands.csv alarms.csv anchors.csv --trip 2
python -m unittest -v
```

The first command shows both ends of the 300 ms window. Look at the signed offsets in `timeline`. The repeated coolant raise at −50 ms stays in the evidence but does not reset the episode. Trip 2 has no recorded active alarms. Its oil alarm lands about **30.39 ms later** after clock correction.

Omit `--trip` for the full merged timeline. A focus window only filters that timeline. Attempt, episode and recovery summaries always use the full recording. Redirect JSON output to a local file for further analysis.

## Input contract

Use the three example CSV headers in order, UTF-8, whole milliseconds since each logger's own origin (0 to 10¹²) and IDs of 1–40 ASCII letters, digits, hyphens or underscores.

- **Commands** use a strictly increasing controller clock for a single bench. Start and set need a target of 0–100000 rpm. Trip interrupts a run. Only a tripped run can restart with its old ID. Stop closes it permanently. Leave rpm empty for both terminal events.
- **Alarms** use a nondecreasing bench clock. Each raise opens an episode by code until its clear. Repeated raises and unmatched clears appear in `anomalies`. Equal-time edges follow file order. Unclosed durations stay null.
- **Anchors** pair observations of the same sync pulse. Supply two or more increasing pairs spanning every alarm. Between adjacent pulses the model assumes linear clock drift. Comparisons use exact fractions before JSON conversion. No extrapolation is allowed.

## Reading the report

An episode gets the latest commanded target at or before onset within a running attempt, excluding its end. This is a setpoint, not measured speed. A trip snapshot includes alarms raised or cleared exactly at the trip with `boundary` set. A null snapshot means the trip lies outside clock coverage. An empty list means no matching recorded alarms. Neither detects lost messages. Check pulse accuracy before interpreting short intervals.

Run A has **550 ms** of closed running time and **250 ms** from trip to restart. Restart wait includes any intervening runs. Open attempts contribute no invented end time. Use the input SHA-256 values and pulse pairs to reproduce the analysis. All bundled logs are invented. Keep permitted private files in `local-data/`. This offline review tool makes no control decisions or causal claims.
