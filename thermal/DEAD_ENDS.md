# Thermal model — dead ends and wrong turns

Things that looked like plausible explanations or promising approaches during
development, turned out to be wrong or not worth it, and why — so they don't
get re-investigated from scratch. See `thermal/ROADMAP.md` for what's actually
planned, and `thermal/SETUP.md`'s "Mogelijke toekomstige verbeteringen" for
ideas here that might be worth revisiting with a smarter approach.

---

## The 1R1C/2R2C physics model (before this branch)

The original approach modeled each room as a physical 1R1C (later 2R2C)
thermal circuit — fitted capacitance, UA, internal/solar gains, COP curves.
It never beat persistence ("temperature stays the same") on 6-hour-ahead
forecasts, even after fixing a bug where `ha_replay_mode()` was blocking 90%
of the real HVAC signal. Room temperatures change slowly (0.07–0.20°C/h) and
the model's extra physical structure mostly added overfitting noise rather
than signal. Replaced with the much simpler data-driven drift model
(`thermal/model.py`). Full old implementation archived on the
`thermal-1r1c-2r2c-archive` branch — recoverable if the drift model's
simplifications ever turn out to be the actual limiting factor.

---

## "Why does `operating` say off while there's clearly real power?" — two wrong diagnoses before the real one

This question came up twice, with a different wrong answer each time, before
landing on the actual cause. Worth reading in full if you hit something that
looks similar — the pattern ("a sensor seems to disagree with a measurement")
recurred and had a boring, unglamorous explanation both times, not a deep
physical insight.

**Wrong diagnosis #1: "the resample pipeline is fine, `operating` just
doesn't confirm low-load activity."** Comparing `operating` against measured
outdoor-unit power at hourly resolution showed operating=false for hours with
real, substantial power. Conclusion at the time: ClimaControl's `operating`
sensor only reports "significant" activity, not low-load operation. **This
was wrong.** The actual cause: `_fetch_bool_series` resampled raw HA history
to 15-minute buckets via `.resample(...).last()` before a later hourly
`.max()` — for a fast-toggling signal like compressor state, a short True
pulse entirely inside one 15-minute bucket that doesn't happen to be the
bucket's *last* sample gets silently dropped, and the later max() can't
recover what was already lost. Confirmed by comparing against **raw**
(unaggregated) HA history: `operating` tracks power within a few seconds,
>99.7% agreement. Fixed in `_fetch_bool_series` (resample via boolean-max
instead of last-then-max).

**Wrong diagnosis #2 (after fixing #1): "genuine low-load operation that
`operating` still doesn't catch."** After the resample fix, one specific
example (2026-01-14, ~19:00 local) *still* showed real, non-fabricated power
(~420W, confirmed via raw history) with `operating` reading false for the
whole surrounding window. Conclusion at the time: this must be a real
ClimaControl behavior — doesn't confirm operation below some load threshold.
**Also wrong.** The user checked raw HA history directly and found `operating`
had **zero recorded state changes for the entire month of January 2026** (and
every month back to project start) — the sensor simply didn't exist yet.
Real installation date: **2026-04-16**. Missing data was being silently
`.fillna(0)`'d into "confirmed not operating" rather than "unknown." (This
turned out to be harmless in practice — every place `operating` is consulted
already falls back to a different signal when it reads false for an entire
system, so "no data" and "confirmed off" produce the same downstream
behavior — but the *diagnosis* was still wrong, and the fan-speed value
investigation below only happened because this was still unresolved at the
time.) Fixed by finding `iu_fan`, a full-dataset-coverage substitute (see
`thermal/power_alloc.py`), used as an additional tier ahead of schema but
below `operating` in the allocation priority cascade.

**Lesson for next time:** before attributing an unexplained sensor
discrepancy to some subtle physical behavior, check whether the sensor has
*any* recorded history for the period in question at all — `zero rows in a
raw history query` almost always means "doesn't exist yet," not "value never
changed."

---

## Fan speed as a power-allocation weight (two attempts)

The goal: when multiple rooms share one outdoor unit, use each room's fan
setting to split the outdoor unit's measured total power between them (e.g.
"unit at fan 5 is probably exchanging more heat than unit at fan 1").

**Attempt 1 — `fan_mode` (the string attribute on `climate.climacontrol_*`,
"auto"/"1"–"4", mapped through `THERMAL_FAN_FRAC`).** Checked solo-active
hours: correlation between fan_mode-derived fraction and measured power was
**negative** (−0.25). Room identity (effectively `nominal_kw`) explained the
power difference far better than fan setting — woonkamer (5kW unit) drew
~0.68kW solo regardless of fan setting, babykamer (2kW unit) drew ~0.29kW.
Abandoned in favor of `nominal_kw` as the static allocation weight.

**Attempt 2 — `iu_fan` (the actual indoor-unit fan-speed sensor, found later
and much better as a full-coverage *gating* signal — see
`thermal/power_alloc.py`).** Checked its raw value (not just >0) against
solo-active power at minute resolution: not monotonic. Woonkamer example:
fan=1 → 292W, fan=2 → 269W, fan=3 → **185W mean, 0W median**, fan=5 → 389W.
fan=3 having a median of exactly zero strongly suggests the fan sits at some
nonzero "idle circulation" level even after the compressor has actually
stopped, rather than dropping straight to 0 — creating lag/noise between the
fan reading and the instantaneous power draw. Not tested at hourly-averaged
resolution (matching what the model actually needs) — noted in
`thermal/SETUP.md` as a possible future refinement, but not chased further.
`iu_fan` is used only as an on/off gate (`> 0`), never as a weight.

---

## `consumption` linear interpolation as a per-room power estimate

`sensor.climacontrol_{room}_consumption` is a cumulative per-room kWh counter
that only updates at round energy thresholds (0.2/0.5/0.8/1.0 kWh, etc.),
resetting to 0 when the unit turns on. The idea: reconstruct a continuous
signal by linearly interpolating between updates (excluding the reset
boundary), which should be naturally resolution-adaptive — frequent updates
during high power, sparse during low power.

Validated against measured system power for solo-active hours (clean ground
truth: 100% of measured power belongs to that one room) and multi-active
hours (sum of interpolated estimates vs. measured total):

| check | correlation | interpolated vs. measured |
|---|---|---|
| woonkamer, solo | 0.276 | 16% (severe undershoot) |
| slaapkamer_groot, solo | **−0.334** | 2% |
| slaapkamer_klein, solo | 0.859 | 37% |
| multi-active, summed | 0.103 | 76% |

Consistent undershoot and inconsistent (once negative) correlation. Root
cause, matching the user's own observation of the raw data: real activity is
*bursty* within a long low-update-frequency gap (one morning example: three
separate on/off cycles over 1h48m produced zero `consumption` updates), so
linear interpolation smears that energy evenly across the whole gap instead
of concentrating it where it actually happened — diluting the estimate well
below the true rate during the actual bursts. The idea itself isn't wrong,
naive/blind interpolation *everywhere* (including low-confidence, sparse
stretches) is. A confidence-aware version — only trust the interpolated slope
when consecutive updates are close together in time, fall back to
`nominal_kw` otherwise — was proposed but not implemented; see
`thermal/SETUP.md`.

**Self-inflicted bug during this investigation, worth flagging separately:**
the first validation pass compared interpolated **kWh-per-hour** estimates
directly against raw **watts** without converting, producing nonsense results
like "344 kW measured" that took a moment to notice. Always sanity-check
units before trusting a correlation/ratio between two independently-sourced
signals — an order-of-magnitude unit bug can look like a real finding at a
glance.

---

## Operational lessons (not modeling dead ends, but cost real time)

- **A single HA history request timeout used to discard an entire entity's
  already-fetched data for the whole requested range**, not just the failed
  chunk (`fetch_ha_numeric_series`/`_fetch_bool_series` had no retry logic;
  one `requests.RequestException` mid-loop propagated and lost everything
  `parts` had accumulated). This is what caused the first full refetch
  attempt to lose `outdoor_temp` and `achter`'s power data silently. Fixed
  with retries + backoff (`_get_with_retry`) — but if you see a field with
  suspiciously sparse/zero data after a fetch that logged a timeout warning,
  this class of bug is worth ruling out again.
- **Raw HA `/api/history/period` queries interpret naive (timezone-less)
  Python `datetime`s as *local* time (Europe/Amsterdam), not UTC** —
  passing a naive datetime built from `datetime.now(tz=timezone.utc)`-style
  UTC-valued construction silently shifts the query window by the local UTC
  offset (1-2 hours). This didn't matter for the codebase's normal
  incremental-cache date *ranges* (gaps are computed consistently regardless
  of the off-by-offset framing), but caused real confusion when manually
  querying raw history to verify a specific hour — burned a couple of
  debugging cycles before being nailed down explicitly.
- **The harness's `run_in_background` Bash tasks got silently killed
  mid-session** (twice) — including `caffeinate`, which matters a lot for a
  multi-hour unattended fetch. Fully detached processes (`nohup ... &
  disown`, not tracked by the harness) and `Monitor` with `persistent: true`
  (rather than a plain backgrounded Bash wait-loop) survived reliably;
  ordinary `run_in_background` did not.

---

## Numbers that were computed on since-superseded data

The original "Case A / Case B" breakdown of `achter`'s power hours (schema
says 2+ rooms eligible; 0 vs. exactly 1 room confirmed `operating`) — 2558
vs. 568 hours, ~7.2%/195kWh at stake in the misallocation case — was computed
**before** the mean-resample-order fix (`fetch_ha_numeric_series`) and before
discovering `operating`'s April 2026 start date. The *qualitative* conclusion
(schema-active isn't the same as actually-running; use a better signal when
one is available) held up and motivated the `operating` > `iu_fan` > schema
cascade in `thermal/power_alloc.py`. The specific percentages should be
treated as illustrative of the scale of the problem at the time, not as
current, authoritative figures for the fixed pipeline.
