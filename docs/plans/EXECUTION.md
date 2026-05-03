# Execution DAG & Parallelization

How `PLAN.md`'s 12 experiments depend on each other, and how much of
the work can run concurrently. Local compute on this Mac is the
binding resource for the experiments themselves; dev attention is the
binding resource for the build phases.

## Hardware budget

Apple Silicon (arm64). Per `sysctl -n hw.ncpu` ≈ 10–12 cores. Each
Z3/cvc5/Yices process is single-threaded; Postgres can use multiple.
Practical concurrent-campaign count: **4–8**, leaving room for the
SUT, dev tools, and us. Parallelism is therefore *not* the
bottleneck; the build-order DAG is.

## Phases at a glance

```
PHASE 0   PHASE 1                  PHASE 2          PHASE 3                   PHASE 4
decisions setup (sequential)       probes (//)      Tier-1 minimal (//)       Tier-2 (//)
done      solvers→model→harness    P1..P7           E1, E5, E9                E2,E3,E4,E6,E8,E11
          ~8–10h dev               ~2h wall (//4)   ~1 weekend (//3 cores)    open-ended (// ~6)
```

`//` = parallel.

## DAG (mermaid)

```mermaid
graph TD
  S0["S0 decisions"]
  S1["S1 solvers.py shim"]
  S2["S2 model.py (SI Adya encoding)"]
  S3a["S3a harness.py (SQLite + Postgres)"]
  S3b["S3b oracle.py (SI checker)"]

  P1["P1 Long Fork hand-encode (1h)"]
  P2["P2 solver model diff (30m)"]
  P3["P3 locality clustering (1.5h)"]
  P4["P4 antichain correlation (1.5h)"]
  P5["P5 pruning class size (1h)"]
  P6["P6 CNF blowup (1h)"]
  P7["P7 PG concurrency obs (2h)"]

  E1["E1 edge-proximate fuzz"]
  E5["E5 motif coverage"]
  E9["E9 model counting"]

  E2["E2 solver portfolio"]
  E3["E3 tracer-bullet"]
  E4p["E4 basin probe"]
  E4["E4 MCMC"]
  E6["E6 HB-DAG"]
  E8["E8 impossible-state KB"]
  E11["E11 differential SUTs"]

  E7["E7 manifold"]:::postpoc
  E10["E10 Elle x-check"]:::postpoc
  E12["E12 multi-clock"]:::postpoc

  S0 --> S1
  S1 --> S2
  S2 --> S3a
  S2 --> S3b

  S3a --> P1
  S2 --> P2
  S3a --> P3
  S3a --> P4
  S2 --> P5
  S2 --> P6
  S3a --> P7

  P1 --> E1
  E1 --> E5
  P6 --> E9
  S2 --> E9

  P2 --> E2
  P3 --> E3
  P3 --> E4p
  E4p --> E4
  P4 --> E6
  P5 --> E8
  E5 --> E8
  P7 --> E11

  E1 -.-> E7
  E5 -.-> E7

  classDef postpoc fill:#eee,stroke:#999,color:#666
```

## Layered view (parallel groups)

Each layer's tasks are independent of one another and can run
concurrently. Layers are listed in execution order.

```
L0  decisions ─────────────────────────────────────────────  done
L1  S1 solvers.py shim ────────────────────────────────────  ~1h dev
L2  S2 model.py ──────────────────────────────────────────  ~3-4h dev
L3  S3a harness.py    │  S3b oracle.py                      ~2h dev each (parallel)
L4  P1 │ P2 │ P3 │ P4 │ P5 │ P6 │ P7                        ~2h wall (4-way //)
L5  E1 minimal        │  E5            │  E9                Tier 1; ~1 weekend
L5+ red-team review per experiment (gates L6)                ~30-45m each (//3)
L6  E2 │ E3 │ E6 │ E8 │ E11                                 Tier 2; gated by probes
L6+ red-team review per Tier-2 experiment                   ~30-45m each
L7  E4 (gated by E3 outcome + E4 basin probe)                Tier 2
L8  E7 │ E10 │ E12                                          Post-POC, deferred
```

## Critical path

The minimum sequence to get *any* result (E1's first anomaly find):

```
decisions → solvers.py → model.py → harness.py → P1 → E1 minimal
   done       1h           4h          2h         1h   ~1 day
                          ──────── critical: ~8–9h dev + 1 day run ────────
```

`solvers.py` and `oracle.py` can run in parallel with `harness.py` if
two Claude streams work in parallel. `model.py` has no parallel
shortcut — it's the foundational artifact and blocks everything.

## Maximum-parallelism points

- **Layer 4 (probes):** 7 probes, all independent after S3 lands.
  At 4 concurrent solver processes, wall-clock ~2h instead of ~10h
  sequential. *This is the highest-leverage parallel point.*
- **Layer 5 (Tier 1):** 3 experiments share encoding but write to
  different campaign directories. Parallel-safe; bottleneck is
  Postgres connection count, not solver.
- **Layer 6 (Tier 2):** up to 5 experiments parallel. Each probe
  having already passed by this point is the precondition.

## Probe ↔ experiment gating table

| Probe | Time | Gates | Negative result kills |
|-------|------|-------|----------------------|
| P1 Long Fork hand-encode    | 1h    | E1            | Hamming-on-predicates as proximity → restructure E1 |
| P2 solver model diff        | 0.5h  | E2            | Solver-shape diversity claim → drop E2 |
| P3 locality clustering      | 1.5h  | E3, E4        | Mutation locality not real → drop E3 + E4 |
| P4 antichain correlation    | 1.5h  | E6            | No corr → drop E6 |
| P5 pruning class size       | 1h    | E8            | Pruning ceiling <5% → drop E8 |
| P6 CNF blowup               | 1h    | E9            | Counting intractable → enumeration only |
| P7 PG concurrency obs       | 2h    | E11           | No measurable overlap → drop E11 |
| E4 basin BFS (gated by P3)  | 2h    | E4            | One basin → drop E4, keep E3 |

## Wall-clock estimates

Conservative (one dev pair, normal weekend):

```
Phase 0   done                     0h
Phase 1   build foundation         8-10h
Phase 2   run all probes (//4)     2-3h wall
Phase 3   E1+E5+E9 minimal         12-16h wall (run overnight)
Phase 4   pick one Tier-2 expt     8-12h wall
                                   ─────
                                   ~30-40h wall ≈ a long weekend
```

Aggressive (two parallel dev streams + overnight runs):

```
Phase 0   done                     0h
Phase 1   foundation in parallel   5-6h
Phase 2   probes (//7)             2h wall
Phase 3   Tier 1 (//3) overnight   8-10h wall, 0h dev
Phase 4   2-3 Tier-2 expts (//)    overnight, 0h dev
                                   ─────
                                   ~16-20h dev + ~24h compute
```

## Where this hits ceilings

- **Postgres connection count.** Default 100. At 4 parallel
  campaigns each with ~10 simultaneous transactions, comfortable.
  Push past 8 campaigns and tune `max_connections`.
- **Solver memory.** Z3 on small skeletons is ~50 MB; 8 parallel
  is ~400 MB, trivial. ApproxMC may be heavier for E9 — measure
  first.
- **Disk write.** JSONL append from multiple campaigns is fine
  with O_APPEND atomicity; just give each campaign its own file.
- **Dev attention.** The real ceiling. Two streams (you + me) is
  the practical max without context-switching cost dominating.

## Recommended sequencing for highest throughput

1. **Now:** I write `solvers.py` + `model.py` + `harness.py` + `oracle.py`
   in one stream. You review as I go.
2. **Once foundation is up:** spawn 4 parallel probe runs (P1, P2, P5,
   P6 first — cheapest). Then P3, P4, P7 as another batch.
3. **Probes done, results in:** triage. Drop dead-end experiments
   *before* writing their full code. The probes save weekend.
4. **Tier 1:** kick off E1 + E5 + E9 in parallel campaigns. Run
   overnight. Wake up with comparison data.
5. **Pick one Tier-2** based on which probe passed most cleanly.

This DAG is the prescriptive version; reality will deviate. The
fast-fail probes are the load-bearing structure — they save the
weekend more than any encoding cleverness.

## Red-Team Agent (skeptical-review gate)

After *every* experiment that produces a result — strong success,
weak result, null, or negative — invoke the Red-Team Agent with a
context block describing the conclusion and code paths. The agent
is context-free by design — no priors from the main conversation,
so the framing must defend itself on the evidence alone. It mutates
the implementation, runs the experiment, observes what changes, and
emits `RED_TEAM_<TAG>.md`.

The review is symmetric: for positive results it tries to inflate
or unmake the apparent effect; for null results it injects known
signals to verify the test could have caught them. A null that
survives the gate is informative; a null that collapses under it
was guaranteed by tooling.

**Persona and prompt template:** `scripts/red-team-prompt.md`.

**How to invoke:** spawn a `general-purpose` agent with the contents
of `scripts/red-team-prompt.md` as the prompt, plus a Context block
describing the experiment, the claims, code locations, isolated
test resources (e.g. `jepsen_smt_redteam` Postgres DB), and any
specific mutations the orchestrator wants tested.

**Validation rule.** A result is *validated* only if the red-team
agent fails to **OVERTURN** its conclusion. **WEAKENS** verdicts
trigger an honest restatement before validation. **OVERTURNS**
verdicts mark the experiment "conclusion artifactual" — restructure
or restate entirely before re-running.

This is engineering discipline, not automation — there is no
mechanical gate. The orchestrator is responsible for invoking the
red-team review *every time* an experiment produces any result,
including nulls.

**Time budget:** ~30–45 min per experiment. Less than 1% of the work
of running the experiment in the first place; pays for itself the
first time it kills a bad claim. (See `RED_TEAM_E1.md` for the
canonical example: the original "20×" headline was killed on a
single mutation, restated as "5×," and re-validated post-fix.)

## Explainer Agent (parallel layer)

Throughout all phases, an Explainer Agent is invoked at every
checkpoint to keep `STATUS.md` (project root) up to date in plain
English for a non-technical reader. The agent does not run
continuously — it is invoked on-demand whenever a journal-worthy
event happens — but conceptually it is the parallel narrative track
running alongside the experiment work.

**Persona and prompt template:** `scripts/explainer-prompt.md`.

**When to invoke (the orchestrator's responsibility):**

- After any phase boundary (foundation built, all probes done,
  Tier 1 minimal complete, etc.).
- After any individual probe lands its result.
- After any experiment hits Minimal or Strong success criteria.
- **After each red-team review completes** — verdict goes in the
  journal whether the claim survived, was weakened, or was killed.
- After any decision is locked in or reversed.
- After any user-initiated change of direction.
- After any unexpected finding worth journaling — failures count.

**How to invoke:** spawn a `general-purpose` agent with the contents
of `scripts/explainer-prompt.md` as the prompt, plus a "Context for
this update" block describing the new event in *layman terms* (not a
log dump). Run in the background after the first invocation so it
doesn't block the main work. The agent reads the existing STATUS.md,
preserves history, refreshes the top sections, and appends a new
journal entry.

**What gets passed in the context:**

- What happened, in 2–4 sentences.
- What we learned from it (the *insight*, not the raw data).
- What it changes about the plan, if anything.
- Refer to PLAN.md / EXECUTION.md / INSTALL_NOTES.md by name if the
  agent needs to read them — don't dump their contents into the
  prompt.

**Style discipline (enforced by the prompt template):** the
explainer never invents results, never adds plans the team hasn't
decided, and never writes more than ~600 words total. It defines
jargon inline, uses analogies, and writes for a smart layman.

**Why this matters operationally:** during long-running campaigns
(overnight Tier-1 runs, parallel probe batches), STATUS.md is the
single document the user can check in the morning to see where
things stand without reading any code or technical output.
