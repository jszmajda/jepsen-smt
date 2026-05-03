# Plan: ghost-family experiment guider end-to-end

**Goal.** Build the closed loop `observation → GhostFamily → ranked probes →
execute against PG → narrow family → repeat`, demonstrated on an Aphyr-style
ambiguous-predicate example, with all soundness gaps in the substrate
encoder closed.

This plan is the executable structure. Dispatch happens via the experimenter
/ red-teamer worktree pattern. Each phase boundary is a synchronization
point at which the orchestrator integrates and decides advance/halt.

## Critical path

```
[Phase 1: substrate hardening]      [Phase 2: guider tier]      [Phase 3: wrap-up]
        |                                   |                           |
   +----+----+----+                     +---+---+---+               +---+---+
   |    |    |    |                     |   |   |   |               |   |   |
 Team Team Team Team                  Team E Team E Team E         FINDINGS  STATUS
  A    B    C    D                      E1   E2    E3              rewrite  scribe
  R4   R4 (closed) R4                   +R1  +R2   +R3
                                                                     final HYPS
```

Phase 1 must close before Phase 2 starts (Team B R4 lands H18 — without it
the guider's verdicts on INSERT+WRITE+READ patterns are unreliable).

Phase 2 is sequential within Team E; each E_n+1 builds on E_n's API.

Phase 3 produces the project's external story.

## Phase 1: substrate hardening (parallel)

### Team A R4 — gate H17 filter 3 to strict-SER only

**Scope:** small. R3 found 2/4 brute-force "over-strict" cases at SER level
where cp says strict-SER but our encoder rejects at SER. Root cause: filter 3
(real-time evidence gating the H17 pair) over-applies at SER and SI. Move
the constraint to strict-SER only.

**Acceptance:** R3's 2 over-strict cases now classify ser at SER level while
remaining strict-SER illegal under real-time. R3's four R2 probes still
strict-SER. Boundary 51/51 + new regression cases for the over-strict shape.
Lattice property test 0 inversions on 5,000+ cases.

**Budget:** ~30 min E + ~30 min R.

### Team B R4 — land H18 fix

**Scope:** substantial. R3 surfaced H18: `_tx_effective_state` drops
pure-WRITE writers on insertable keys, producing false-negatives in all four
production checkers on the basic pattern `T0 INSERT(0,1); T1 WRITE(0,2);
T2 r(0)=2`.

**Acceptance:**
- H18 witness classifies strict-serializable.
- Bug A (case 24 `check_strict_ser` on WRITE-DELETE-WRITE-NULL) closes via
  the same fix or is independently fixed.
- Boundary corpus includes the H18 witness.
- Brute-force property test raised to N_LIMIT=5.
- Property test passes 100%.

**Approach:** rework `_tx_effective_state` so a pure-WRITE on a key with at
least one committed inserter yields `(tid, value)` conditional on
"`commit[inserter] < commit[writer]`" as an activation precondition. The
encoder picks up the precondition as part of the read-from constraint set.

**Budget:** ~60-90 min E + ~45-60 min R. Cap at R5 if R4 OVERTURNS.

### Team C — CLOSED

No R4. Residual `dict(rows)` cross-cutting audit is backlog.

### Team D R4 — minor cleanups

**Scope:** small. R3 found four minor weaknesses:
1. F1 lint regex evasion (`(nth pred-json 0)` form bypasses).
2. F4 probe records exception-class drift but `lein run` exits 0.
3. F3 default-True introduces latent regression risk for aborted-before-pr
   observations.
4. F4 docstring narrative too broad.

**Acceptance:** all four addressed. Audit + lint + probes still 12/12.

**Budget:** ~30 min E + ~30 min R.

### Phase 1 integration

After all three R4s land:
- All teams CLOSED → advance to Phase 2.
- Team B not CLOSED → spawn Team B R5 (one more cycle).
- Team B not CLOSED after R5 → CAPPED. Document H18 as known soundness gap.
  Phase 2 proceeds with explicit "verdicts may be unreliable on
  pure-WRITE-on-insertable-keys patterns" caveat in the demo output.

## Phase 2: guider tier (Team E, sequential)

### Team E E1 — GhostFamily API (H12)

**Deliverable:** `src/jepsen_smt/ghost_family.py` exposing:
```python
@dataclass
class GhostFamily:
    forced_versions: dict[(snapshot_tid, key), value]
    free_versions: dict[(snapshot_tid, key), set[value]]   # bounded enum
    consistent_with: dict[level, bool]
    family_size: int | None    # None if intractable; else integer
    notes: list[str]

def extract_ghost_family(obs: Observation) -> GhostFamily: ...
```

**Implementation:** compose VSet algebra (Team C's `vset.py`) for the
symbolic narrowing + counting (Team B's `counting.py` post-H18) for size +
the encoder (Teams A/B post-fix) for level-acceptance + bounded enumeration
of value-space for forced-vs-free decomposition.

**Cross-validation:** for boundary corpus cases that have predicate reads,
the GhostFamily's `consistent_with` should match `inference.classify`.

**Acceptance:** API works on the H11 family demo input plus 5+ boundary
corpus cases with predicate reads. Cross-validation matches.

### Team E R1 — red-team H12

Standard mutation pattern. Look for: bad enumeration bounds; symbolic vs
enumerated mismatch; aborted-tx leakage; stale state from VSet's
`narrow()`.

### Team E E2 — Probe ranker (H14a)

**Deliverable:** `src/jepsen_smt/experiment_guider.py` exposing:
```python
@dataclass
class Probe:
    schedule_events: list  # ready for run_postgres_scheduled
    expected_info_gain: float
    explanation: str
    cost_estimate_ms: float

def propose_probes(family: GhostFamily, k: int = 5) -> list[Probe]: ...
```

**Probe types:**
- **Point-pin**: read a single free-position key. Maximum info per probe;
  collapses one ghost dimension.
- **Predicate-split**: ask `('lt', 'v', X)` or `('range', 'v', lo, hi)`
  partitioning a free-set. Splits family by a half-plane.
- **Real-time inject**: a transaction whose `start_ns` falls in a target
  window, forcing strict-SER constraints excluding reorderings.

**Information gain:** entropy reduction over the family. Approximate via
counting before vs. after the probe (using Team B's counter).

**Acceptance:** ranker produces ordered probes on a synthesized
`GhostFamily`. Top-1 probe demonstrably reduces family size more than
random selection on a hand-crafted case.

### Team E R2 — red-team probe ranker

Look for: probes that don't actually narrow; over-counting info gain;
proposed probes that violate the harness's contract.

### Team E E3 — End-to-end demo (H14 full)

**Deliverable:** `scripts/h14_aphyr_demo.py` — full loop demonstration.

**The example.** Aphyr's brief uses `WHERE n % 2 = 0`. Our predicate
vocabulary lacks `mod`, so use the structurally-equivalent
`('range', 'v', 50, 100)` over a 3-key universe with bounded values:
- T0 reads `range,v,50,100` returning `[]`.
- The ghost family: each key is in {<50, >100, unborn} (×3 keys = up to
  27 candidate states under bounded value enumeration).
- Probes:
  1. Point-read `r(0)` collapses key 0's ghost.
  2. `('lt', 'v', 50)` returning some keys eliminates the "<50" branch
     for those keys.
  3. `('gt', 'v', 100)` similarly.

**Loop:**
```python
obs = run_postgres_scheduled(initial_skeleton, initial_schedule)
family = extract_ghost_family(obs)
trace = [family.summary()]
while family.free_versions and budget_remaining:
    probes = propose_probes(family, k=3)
    chosen = probes[0]
    new_obs = run_postgres_scheduled(chosen.schedule_events)
    obs = merge_observations(obs, new_obs)
    family = extract_ghost_family(obs)
    trace.append(family.summary())
print_trace(trace)
```

**Acceptance:** loop executes against PG without errors, family converges
within bounded iterations OR explicitly reports irreducible ambiguity.

### Team E R3 — red-team demo

Final attack. Edge cases the demo glosses over: probe failure mid-loop;
PG returning unexpected results; family non-convergence; budget exhaustion.

### Phase 2 integration

Each Team E round is gated on the prior. R OVERTURNS triggers E_n rework.
Cap at R3 + one rework per E_n. CAPPED → known limitation in Phase 3
write-up.

## Phase 3: wrap-up

### FINDINGS.md rewrite

Reflect post-pivot final state:
- Substrate teams (A/B/C/D) status.
- Soundness gaps closed.
- GhostFamily API and what it exposes.
- Experiment guider and how it ranks probes.
- Aphyr-equivalent demo result.
- Honest limitations.

### STATUS.md scribe update

Layman-readable journal entry covering:
- Why we ran the four-team substrate work first.
- The H18 finding and its fix.
- The pivot to actually building the guider.
- The demo and what it showed (or didn't).

### Final HYPOTHESES register sweep

Every status updated. Retired hypotheses moved to the bottom. New hypotheses
that emerged in flight (any Hn+1) added.

### Termination

PushNotification on completion. Halt — no further wakeup.

## Scribe touchpoints

The Explainer Agent (`scripts/explainer-prompt.md`) updates `STATUS.md` at
each phase boundary, in addition to the final Phase 3 entry:

- **After Phase 1 closes**: scribe entry on substrate hardening — "we
  found and closed two soundness gaps in the encoder before building the
  experiment-guider."
- **After Phase 2 closes**: scribe entry on the guider build — "the loop
  is wired up and the demo ran (or didn't)."
- **In Phase 3**: scribe writes the final journal entry covering the
  three-phase arc.

These run in the background after orchestrator integration completes for
each phase, parallel to the next phase's dispatch.

## Convergence rules

- **CLOSED**: latest R verdict is SUPPORTS_CLAIM with no new substantive
  findings.
- **ITERATING**: R verdict is WEAKENS or finds in-scope issues; spawn next
  round automatically.
- **CAPPED**: 3 rounds in a phase consumed for substrate teams; 2 rounds
  per E_n in Phase 2. Document remaining gaps as known limitations and
  advance.
- **ESCALATE**: a CAPPED team blocks the critical path AND has unresolved
  soundness issues. PushNotification + halt for user input.

## Untended execution mechanics

Loop is event-driven on `<task-notification>` arrivals:

1. Notification arrives; orchestrator marks task done, reads agent report.
2. If team's hypothesis is CLOSED for its phase, advance to next role
   (E_n→R_n→next-team's-E or phase boundary).
3. If ITERATING, dispatch next round of same team.
4. If CAPPED, record caveats and advance.
5. At phase boundary: all phase teams CLOSED-or-CAPPED → dispatch next phase.
6. Phase 3 completion: PushNotification + halt.
7. ESCALATE: PushNotification + halt.

No external `ScheduleWakeup` needed — task notifications are the wake
events. The orchestrator stays alive within the conversation until the
terminal state.

## Failure handling

- **Phase 1 doesn't close**: cap Team B at R5; document H18 as known gap;
  Phase 2 proceeds with caveats embedded in every demo output line.
- **Team E E3 demo doesn't converge**: document why. Honest "we built it
  but it didn't reach convergence on this example because X" is a real
  result and gets written into FINDINGS.
- **New H surfaces** (like H17→H18): add to register; spawn follow-up round
  if it blocks Phase 2; otherwise backlog.

## What this plan does NOT do

- Does not extend predicate vocabulary (no `mod`). Aphyr's literal example
  is approximated by `range`. The structural shape is preserved; the
  specific arithmetic isn't.
- Does not build a generalized harness for arbitrary SUTs. PG-only.
- Does not produce a soundness proof. Property tests are empirical.
- Does not replace Elle. The demo demonstrates a capability Elle's `cp`
  doesn't expose; it doesn't argue cp is wrong on its own ground.

## Backlog (post-completion)

- `dict(rows)` cross-cutting audit (Team C R3 residual observation).
- Predicate vocabulary extension (`mod`, `like`).
- Bigger Hermitage-style external corpus.
- Multi-clock distributed extension (PLAN.md E12).
- Performance crossover measurement at scale.
