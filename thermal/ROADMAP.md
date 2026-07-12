# Thermal control algorithm — roadmap

Goal: a controller that decides, per room, when to precondition and what
setpoint to run, to minimize electricity cost under a dynamic contract while
keeping each room's temperature inside its normal comfort band whenever that
band is active — validated by backtesting a full year of real data and
reporting "actual historical cost" vs "our optimizer's cost," with a path to
deploy the result as a real HA controller.

This assumes [`thermal/SETUP.md`](SETUP.md) (calibration/validation) already
works for your house.

---

## Phase 0 — Foundations (done)

- Drift model per room: `dT/dt = q0 + a·(T_out−T_room) + b·PV`, fit with
  intercept on an aggregated (6–24h) window instead of raw hourly data —
  fixes the noise-dominated 1h fit that gave e.g. babykamer a physically
  impossible negative `a`.
- `ha_replay_mode` (schema-based cool/heat/off classification) validated
  directly against raw HA history: schema-off ⟺ exactly 0W outdoor power,
  100% of the time. Reliable.
- `operating` sensor resample bug fixed (`thermal/loader.py`) — was silently
  dropping sub-15-minute pulses; confirmed via raw HA history that
  `operating` now tracks outdoor power within a few seconds.
- Mean-resample order bug fixed (`fetch_ha_numeric_series`): HA's recorder is
  log-on-change, so a stretch with no raw samples means the value held
  constant, not that data is missing. Resampling straight to hourly buckets
  before reconstructing that held value fabricated non-zero readings during
  genuinely idle hours (confirmed against a case the user verified directly
  in the HA UI). Fixed by reconstructing at fine (1min) resolution first,
  then averaging.
- `iu_fan` (indoor-unit fan speed) identified as a full-window gating signal
  — covers the entire usable dataset (since ~installation, matching room
  temp coverage) unlike `operating` (only from 2026-04-16). Validated against
  raw history: drops to 0 exactly during an independently-confirmed
  zero-power hour. Its *value* (fan level 1–5+) turned out not to be a
  reliable power-split weight at minute resolution (noisy/non-monotonic,
  possibly idle-circulation-at-nonzero-fan) — used only as an on/off gate,
  not a weight; `nominal_kw` remains the split weight.
- Power allocation (`thermal/power_alloc.py`): splits an outdoor unit's
  measured total power across simultaneously-active rooms on that system,
  weighted by characteristic capacity (`nominal_kw`). "Active" is decided by
  a three-tier cascade — `operating` (most precise, narrowest coverage) >
  `iu_fan` (full coverage) > schema (always available, coarsest, only used
  when neither of the above has data) — each tier already falls back
  cleanly to the next when it has no data for a given hour, so this
  degrades gracefully across the whole dataset without special-casing.
- Cooling/heating rate: fit both a flat rate (°C/h) and a power-proportional
  rate (°C/h per kW allocated), keep whichever gives lower RMSE per
  room/mode. The power-proportional form is the one that matters for
  everything below — it's the only one that extrapolates to schedules never
  actually observed (e.g. "this room, alone, at full output"). It also turns
  out to be robust to a real problem the flat rate has: `schema_koeling`/
  `schema_verwarming` active means "a band is currently scheduled," not
  "the compressor is currently running" (confirmed: the control chain is
  reactive — a band breach triggers `_klimaat`, which triggers the actual
  HVAC automation — so a room can sit inside its band, compressor fully
  idle, for hours while schema still reads active). The flat rate averages
  over those idle-but-scheduled hours and gets diluted; the power-rate fit
  regresses against *measured* allocated power, which is genuinely ~0 during
  those hours, so they naturally drop out.
- Raw HA cache moved from one file per whole config to one file per
  individual field (`thermal_ent_*.pkl`) — adding a new tracked signal (like
  `iu_fan`) or changing one room's entity mapping now only fetches that
  field, not a full-year refetch of everything. Existing cache migrated
  in-place rather than re-fetched from scratch.

See `thermal/SETUP.md`'s "Mogelijke toekomstige verbeteringen" for ideas
investigated but not (yet) built: confidence-aware `consumption`
interpolation, and adding `{room}_klimaat` to the pipeline.

---

## Phase 1 — Band/demand model

**Deliverable:** for every room and every historical hour, `(band_active,
t_min, t_max)` — was the comfort band enforced, and what were its bounds.

This is pure data extraction from what's already in `thermal_df` — no new HA
integration knowledge needed:

- `band_active = schema_enable & ~schema_gepauzeerd & (koeling_active | verwarming_active)`
- `t_max = koeling_sp` when `koeling_active`, `t_min = verwarming_sp` when
  `verwarming_active` (both can be set at once — 163/8734 hours on `achter`
  had both flags active simultaneously; needs a resolution rule, e.g. treat
  as `[verwarming_sp, koeling_sp]` if both are sane, else prefer whichever
  `ha_replay_mode` picks).
- Backtesting uses the band **as historically recorded** — that's the
  fairest comparison (same comfort requirement for both the real world and
  the optimizer). Whether to relax the band when `aanwezigheid` is false is
  a later, separate optimization (Phase 4+), not part of the baseline
  comparison.

**Verification:** plot band bounds vs. measured temperature for a handful of
real days per room, eyeball that it matches what you'd expect from your own
memory of the schedule.

---

## Phase 2 — Cost/optimization model

This turns out to be structurally the same problem this repo already solves
for battery arbitrage in `simulation/simulator.py::_optimize_arbitrage`
(`scipy.optimize.linprog`, decision variables stacked into one vector,
bounds arrays, HiGHS backend) — reuse that pattern rather than building new
LP machinery.

**Why it's linear:** with the drift model, `T_room(t+1) = T_room(t) +
dt·(q0 + a·(T_out(t)−T_room(t)) + b·PV(t) + rate_room · P_room(t))` is affine
in `T_room(t)` and `P_room(t)` (T_out and PV are known forecast inputs, not
decision variables) — a proper discrete-time linear system, so the whole
multi-room, multi-hour problem is an LP, not a nonlinear one.

- **Decision variables:** `P_room(t) ∈ [0, P_room_max]` kW, continuous, per
  room per hour (heat and cool share one variable per room since a room is
  never in both modes at once).
- **State:** `T_room(t)` for every room/hour, linked by the dynamics above.
- **Shared-capacity constraint:** `Σ P_room(t) ≤ P_sys_max(t)` for rooms on
  the same outdoor system (from `OUTDOOR_SYSTEMS[...]["max_elec_kw"]`, or an
  empirical max from the historical `hvac_power_kw_{sys}` series — the
  empirical max is probably tighter/more honest).
- **Comfort constraint:** `t_min(t) ≤ T_room(t) ≤ t_max(t)` when
  `band_active(t)` (from Phase 1). Decide hard vs. soft (penalty) — soft is
  safer given the drift model isn't perfect (see Phase 4); a hard constraint
  can make the LP infeasible if the model is even slightly wrong at the
  boundary.
- **Cost:** `Σ_room Σ_t P_room(t) · dt · dynamic_import_price(price(t))` —
  reuse `pricing.py::dynamic_import_price` directly, same price series the
  battery simulator already loads.
- **Horizon:** solve day-by-day or week-by-week with a continuity constraint
  (`T_room` at the end of one block = start of the next) rather than one
  whole-year LP — almost certainly faster and rooms don't have meaningful
  thermal memory across many days anyway.

**Deliverable:** a solver function — given a room set, a horizon, band
constraints, price series, and weather forecast — returns `P_room(t)` and
the resulting `T_room(t)` trajectory + cost.

---

## Phase 3 — Backtest / counterfactual comparison

- **Baseline cost:** `Σ measured_power(t) · dt · price(t)` from the actual
  historical `hvac_power_kw_{sys}` series, allocated the same way as Phase 0
  (or just the system total — simpler and avoids compounding two estimates).
- **Optimized cost:** Phase 2's solver run against the *same* year's
  weather, price, and Phase-1 band requirements.
- **Savings = baseline − optimized**, both absolute and %.
- **Fairness check, not optional:** report band-violation stats (max
  overshoot, hours out of band) for the optimized run too. The optimizer
  must not "win" by quietly loosening comfort — if it does, the comparison
  is meaningless.
- Reuse the existing report-generation pattern (`analysis/html_reporter.py`
  / `thermal/pipeline.py`'s self-contained HTML report style) rather than
  inventing a new one.

---

## Phase 4 — Extrapolation guardrails

The optimizer will propose schedules that never actually happened
historically (e.g. preconditioning a room solo, 4 hours before its band
normally activates, when historically it was almost always paired with
another room on the same system). The model is fit on what *did* happen —
this is a genuine out-of-distribution risk, not a hypothetical one.

Mitigations, roughly in order of how much they're worth doing before trusting
results:

1. Prefer rooms/modes with `drift_r2` above the low-confidence threshold and
   `*_uses_power` power-proportional fits (already computed) — don't let the
   optimizer lean hard on a room whose rate estimate is shaky.
2. Bound how far outside the historically-observed operating envelope a
   solution can go (e.g. cap solo-preconditioning duration, cap how far
   `P_room(t)` can sit below the historical "when paired" allocation) —
   crude but keeps the optimizer inside territory the model has actually
   seen.
3. There is no ground truth for counterfactual schedules offline — the real
   validation eventually has to be a cautious live trial (see Phase 5/6),
   not more backtesting.

These are model-trust guardrails (is the *prediction* reliable enough to
act on). The hard safety interlock — user override always wins, no
exceptions — is a separate, more fundamental guardrail; see Phase 5's
control priority model.

---

## Phase 5 — Deployment path

**Control chain (confirmed):**

```
[Scheduler integration] → schema_koeling / schema_verwarming
                           (time-varying band: upper/lower bound)
                                    ↓
                    room temp breaches a bound, AND not away-mode
                                    ↓
                    {room}_klimaat (climate template helper)
                    set to heat/cool @ the exact boundary temp that was hit
                                    ↓
                    automation triggered by _klimaat change:
                    + fixed offset correction
                    + (winter) boost mode: setpoint escalation if far from target
                    + fan swing mode
                                    ↓
                    climate.climacontrol_{room}_climate → MQTT → MHI unit
                    (unit's own thermostat loop uses a BLE room sensor via
                     ClimaControl, not its own inaccurate internal one)
```

ClimaControl itself is a homebrew MQTT bridge to the Mitsubishi Heavy
Industries protocol — no logic of its own, a direct stand-in for the
physical remote. `{room}_klimaat` is the real control lever: it's already
in `room_entities.py::room_key()`'s entity map but **not currently fetched**
by `thermal/loader.py` — worth adding once Phase 5 implementation starts,
both as the override target and as a cleaner ground-truth "was heat/cool
actually commanded" signal than reconstructing it from schema state.

**Confirmed: writing to `climate.{room}_klimaat` directly (mode + target
temp) triggers the same automation a real band breach would** — offset,
boost, fan swing all still apply, so a controller doesn't need to reimplement
any of that correction logic, just decide *when* and *at what target* to
call for heat/cool.

**Revised: away-mode is not an absolute gate.** Preconditioning a room ahead
of *anticipated* presence, while electricity happens to be cheap right now,
is exactly the kind of thing worth doing — away-mode shouldn't unconditionally
block the controller, but the controller does need a presence-forecast
signal (not just current away/home state) to judge whether preconditioning
now is worth the risk that the anticipated arrival doesn't happen. This is
a real missing building block — statistical presence prediction from
historical `aanwezigheid` (hour × weekday, roughly what the now-deleted
`thermal/presence.py` did for the old 1R1C control strategy) is a reasonable
starting point, not something to build from scratch conceptually, just not
in a form worth reviving as-is.

**Control priority model (your design, adopted):** three tiers, strictly
ordered —

1. **User override** (highest priority, always wins). Touching `_klimaat`
   directly already puts the existing system into "override" mode (until
   next schema block, or until a fixed time, revertible via "resume
   schedule"). Any automated tier below this must check for and fully defer
   to an active user override — this is *the* hard safety interlock, more
   fundamental than anything in Phase 4's model-trust guardrails.
2. **Precondition override.** For conditioning outside the currently
   scheduled band (e.g. an empty room ahead of anticipated arrival, or
   extending past a block boundary for price reasons) — uses the *same*
   override mechanism a manual touch would use (write `_klimaat`, flag
   override active, expire at a fixed time — the point where the LP's
   horizon says the preconditioning is no longer worth it, or the next
   schema block starts). No new HA machinery needed, just driving the
   existing one algorithmically. This also directly answers the earlier
   open "how does control get handed back" question — it doesn't need a
   bespoke answer, the override's own expiry (fixed-time or until-next-block)
   already handles it.
3. **In-band setpoint nudging.** For cost optimization *within* an already-
   active scheduled block — instead of the reactive automation always
   setting `_klimaat` to the exact boundary temperature that was breached,
   it could consult the optimizer's currently-desired within-band target
   (e.g. run harder now, cheap hour, to coast through an upcoming expensive
   one, while never leaving the schedule's band). This needs no override
   state at all — it's a small change to the *existing* automation's
   setpoint-selection logic, remains fully and transparently overridable by
   a direct user touch (which still enters tier 1), and is the lowest-risk
   place to start deployment, likely before tier 2.

Deployment sequencing follows the tiers: start with (3), since it changes
the least (one existing automation's setpoint formula) and can't act outside
a band the schedule already sanctioned; add (2) once (3)'s savings and
behavior are understood.

---

## Sequencing

| Phase | Depends on | Needs from you |
|---|---|---|
| 1 — Band model | Phase 0 done | — |
| 2 — LP formulation | Phase 1 | — |
| 3 — Backtest report | Phase 2 | — |
| 4 — Guardrails | Phase 3 results | — |
| 5 — Deployment design | Phase 3/4 confidence | control-handback behavior (see above) |
| 6 — Live trial | Phase 5 | go/no-go per room |

Phases 1–4 are independent of the HASS walkthrough and can start now. I'd
suggest doing Phase 1 next, once the current `operating`-fix cache refetch
finishes and I've confirmed the power-proportional rates hold up.
