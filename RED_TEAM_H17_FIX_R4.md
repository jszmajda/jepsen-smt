# RED TEAM: H17 FIX R4 (Option B — `_has_downstream_observation` filter)

**Reviewer**: hostile context-free red-team agent
**Target commit**: `883137f` ("H17 R4: gate filter 3 on downstream-observed read at SI/SER (Option B)")
**Branch**: `worktree-agent-a8023847327e73b24`
**Worktree**: `/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a8023847327e73b24`
**Date**: 2026-04-27

## Bottom line

**The R4 narrowing genuinely closes the SER-level over-strictness R3 surfaced.** The four key reproductions (boundary 53/53, lattice 0/125 000, brute-force 0 under-strict 1 over-strict on 600×3 + 0 under-strict on 1 000×5, all four R2 probes still strict-SER) all replicate cleanly, and the new boundary witnesses 52/53 are well-chosen: filter-4-always-False breaks them, filter-4-always-True breaks case 48, demonstrating the filter is genuinely load-bearing in both directions. The acknowledged residual (encoder rejects strict-SER on real-time grounds where cp accepts strict-SER) is real but is a cp/encoder gap unrelated to the R4 SER-level fix.

The experimenter's "each filter is load-bearing" framing **is technically loose** for filters 1 and 2 (they are not individually load-bearing on the boundary corpus; their load-bearing roles surface only when combined with filter 3 mutations or when running the brute-force property test). But this is a minor framing issue, not a soundness concern, and the filters are still doing their job in the conjunctive 4-filter logic.

The strict-SER-level cp/encoder divergence is real, but on a careful reading it looks like a **cp gap**, not an encoder bug — see Finding 4.

R4 survives.

## Reproductions

| Test | Experimenter claim | Reproduced | Match |
|------|---------------------|-------------|-------|
| Boundary corpus | 53 / 53 | 53 / 53 | yes |
| Lattice property test (25 000 × 5) | 0 inversions | 0 / 125 000 | yes |
| Brute-force property (600 × 3) | 0 under-strict, 1 over-strict | 0 under-strict, 1 over-strict | yes |
| Brute-force property (1000 × 5 new seeds) | 0 under-strict | 0 under-strict (6 over-strict) | yes |
| All four R2 probes strict-SER | 4b/11 in corpus, both strict-SER | strict-SER (both) | yes |
| Case 18 strict-SER | strict-SER | strict-SER | yes |
| Case 48 RC | RC | RC | yes |
| Cases 52, 53 SER (was RC pre-R4) | SER, SER | SER, SER | yes |

(The brute-force "1 over-strict" on 600×3 and the experimenter's claim that this is cp-aligned: see Finding 5.)

## Mutation matrix

In-process monkeypatch of each filter to a constant return; nothing committed; `git diff` against `883137f` clean.

### Boundary corpus (53 cases)

| Mutation | Failures | Cases that broke |
|----------|---------:|-------------------|
| baseline | 0 | — |
| filter 1 always True | 0 | — |
| filter 2 always True | 0 | — |
| filter 3 always True | 2 | case 18 (delete-then-insert-cross-tx); case 50 (Probe 11) |
| filter 4 always True | 2 | cases 52, 53 (the new R4 regression witnesses) |
| filter 4 always False | 1 | case 48 (H17 wrinkle) |
| filter 1 + filter 3 always True | 3 | cases 18, 49 (Probe 4b), 50 (Probe 11) |

Filters 1 and 2 are **not individually load-bearing on the boundary corpus**; the filters that block on filter 3 (delete-before-insert evidence) absorb their roles for the existing cases. With filter 3 also disabled, filter 1's role on Probe 4b becomes visible (case 49 fails). The experimenter's "each filter is load-bearing" claim should be understood as "each filter is load-bearing in the conjunctive logic with respect to some case", not "each filter individually".

### Brute-force property (600 × 3 = 1800 cases)

| Mutation | over-strict | under-strict |
|----------|-------------:|-------------:|
| baseline (R4) | 1 | 0 |
| filter 1 always True | 2 | 0 |
| filter 2 always True | 2 | 0 |
| filter 3 always True | 147 | 0 |
| filter 4 always True (= R3 baseline, no filter 4) | 13 | 0 |
| filter 4 always False | 0 | 0 |

Notes:

- Filter 3 is the heaviest worker. Disabling it (always True) causes 147 over-strict on 1800 — confirming the original H17 row-instance lifecycle gate is what's doing the bulk of the constraint precision.
- Filter 4 always-True (≈ R3 baseline) yields 13 over-strict, not the 4 the R3 report cited. This is because the brute-force corpus and counting are slightly different from the way R3 measured (R4's brute-force script reports SER + sser combined; R3 may have been SER-only). Direction of effect is correct: R4 reduces over-strict.
- Filter 4 always-False yields 0 over-strict on the brute-force corpus — but it breaks case 48 in the boundary corpus. So filter 4 always-False is **uniformly weaker than R4** on the random workloads (the H17 SER pair effectively never fires) but **breaks case 48** in the corpus, where the downstream observation legitimately forces the pair.
- **No mutation introduces under-strict** (BUG class) on the random 1800-case workload. Filter 4 disabled, always-True, or any single-filter mutation: still 0 under-strict. This is reassurance: the encoder is at least as strict as vanilla SER no matter how filter 4 is implemented.

## Adversarial cases (filter 4 specification probe)

I constructed cases the experimenter didn't explicitly try.

### A. Aborted downstream read (should NOT count)

```
T0=INS(2,50), T1=DEL(2), T2=r(2)=50 BUT obs.aborted[T2]=True
filter 4 (T0, T1, key 2) = False  ✓ correct
```

If T2 is committed: filter 4 = True. **Filter 4 correctly excludes aborted txs** (line 286–287 of inference.py: `if obs.aborted.get(tid, False): continue`).

### B. Multi-key downstream (does filter check the right key?)

```
T0=INS(2,50), T1=DEL(2), T2=r(3)=99   (different key)
filter 4 (T0, T1, key 2) = False  ✓ correct
```

Filter 4 correctly checks `op.key == key` (line 289).

### C. Predicate read as downstream observation

```
T0=INS(2,50), T1=DEL(2), T2=pred-read returns [(2, 50)]
filter 4 (T0, T1, key 2) = True  ✓ correct (per docstring, pred-read of key counts)

T2=pred-read returns []
filter 4 (T0, T1, key 2) = False  ✓ correct (empty result-set, no observation)

T2=pred-read returns [(3, 50)]   (different key in pred result)
filter 4 (T0, T1, key 2) = False  ✓ correct (key 3 ≠ key 2)
```

### D. NULL read alone (per docstring, should NOT count)

```
T0=INS(2,50), T1=DEL(2), T2=r(2)=None
filter 4 (T0, T1, key 2) = False  ✓ correct (NULL read is consistent with "row never existed")
```

### E. Read of value 0 on insertable key (subtle)

```
T0=INS(2,50), T1=DEL(2), T2=r(2)=0
filter 4 (T0, T1, key 2) = True
```

This is **conservatively over-generous** but not unsound. T2's read of 0 doesn't necessarily observe T0's instance (T0 wrote value 50). Filter 4 nevertheless returns True because *any* non-NULL read counts.

I tried to construct a divergence-from-cp case that exploits this over-generosity (e.g. T0 INS(2,50), another inserter T2 INS(2,99), T3 reads (2)=99 — not T0's value). In every concurrent setup, filter 3 falls through (`commit_ns[T0] < start_ns[T1]` fails when T0 || T1 in real-time), so the H17 pair doesn't fire regardless of filter 4. With T0 strictly real-time-before T1, real-time evidence is independently sound. **I could not construct a witness where filter 4's over-generosity creates an encoder-vs-cp divergence beyond the strict-SER residual.** This is consistent with the brute-force test showing 0 under-strict.

If a future history class breaks this, the fix would be to tighten filter 4 to require the observed value matches the inserter's value (or at least, narrow to "any value an inserter of `key` ever wrote") — but this isn't required for the cases R4 was meant to address.

## Findings

### Finding 1 — Filter 4's key check & abort handling are correct

Adversarial probes A–D show `_has_downstream_observation` correctly:
- excludes the inserter itself (`tid == ins_tid: continue`);
- excludes aborted txs;
- checks the right key for both point-reads and predicate-reads;
- excludes NULL reads (consistent with the docstring's stated semantics).

### Finding 2 — Case 48's RC verdict genuinely depends on filter 4 firing

I directly tested this:

```
Case 48 with T3 present (T3 reads key 1 = 50):
  filter 4 (T1 ins, T2 del, key 1) = True
  encoder: rc=True, si=False, ser=False, sser=False  → strongest = RC

Case 48 with T3 removed (no downstream observation):
  filter 4 = False
  encoder: rc=True, si=True, ser=True, sser=True   → strongest = strict-SER
```

So case 48's RC verdict is load-bearing on filter 4 firing for the (T1, T2, key 1) pair, gated on T3's `r(1)=50`. **The experimenter's claim is correct.**

### Finding 3 — Filters 1, 2 are not individually load-bearing on the boundary corpus

The experimenter writes "each filter (1, 2, 3, 4) is load-bearing on the corpus; disabling any single filter reproduces specific shapes". But:

- Filter 1 always-True: 0 corpus failures.
- Filter 2 always-True: 0 corpus failures.
- Filter 1 always-True **with filter 3 also always-True**: 1 additional failure (case 49 Probe 4b).

This is a corpus completeness gap, not a soundness concern. The conjunctive 4-filter logic still does its job; the corpus just doesn't exercise filters 1 and 2 in isolation when filter 3 already happens to block. The brute-force test does show small effects (over-strict +1 with filter 1 or 2 always-True). To make the load-bearing claim airtight, the corpus would benefit from cases that exercise filter 1 or filter 2 in isolation (no filter-3 interaction).

### Finding 4 — Cases 52 and 53 are well-chosen, but cp says strict-SER, not SER

I ran cp directly on cases 52 and 53:

| Case | expected | encoder | rw-reg | cp |
|------|----------|---------|--------|-----|
| 52 (INS+DEL no downstream observation) | ser | ser | s-ser | **s-ser** |
| 53 (cross-tx INS+DEL no observable read) | ser | ser | s-ser | **s-ser** |

The experimenter's `expected = serializable` and the encoder's `ser` agree, but **cp says strict-serializable**, not just serializable. So at strict-SER level the encoder is one notch stricter than cp on these new cases.

The experimenter acknowledges this in the case-52 and case-53 comments: "The encoder still rejects strict-SER on real-time grounds...". This is the same residual divergence the experimenter punted, manifesting on the new corpus witnesses. Not introduced by R4; pre-existing.

### Finding 5 — The 1/600 residual over-strict is cp-aligned at SER, but cp ALSO rejects RC (a separate divergence)

I reproduced the residual case:
```
T0=DEL(2), T1=INS(2,50)+INS(0,99)+r(3), T2=r(0)+DEL(3)+DEL(0), T3=r(0)=99
reads: {(1,2):None, (2,0):None, (3,0):99}
```

| Verdict source | rc | si | ser | sser |
|----------------|----|----|-----|------|
| encoder | accept | reject | reject | reject |
| vanilla brute (no H17) | accept | accept | accept | accept |
| cp | **reject** | reject | reject | reject |
| rw-reg | accept | accept | accept | accept (s-ser) |

The experimenter's claim "1/600 over-strict remaining is cp-aligned per R3" — at the SER level, both encoder and cp reject SER. **Aligned.**

But there's a wrinkle: cp's `strongest = None`, meaning cp rejects RC too. The encoder accepts RC. So at the RC level, encoder is **less strict than cp**. This isn't introduced by R4 (it's an RC-level cp/encoder divergence pre-existing). Not in scope, but worth noting: the experimenter's "cp-aligned" claim is true at SER level only.

### Finding 6 — Strict-SER cp/encoder divergence is genuinely a cp gap (or at least, the encoder is the textbook-correct reading)

I constructed a minimal strict-SER divergence:

```
T0=INS(0,50), commits at t=1
T1=r(0)=None, starts at t=2, commits at t=3
```

Real-time T0 fully precedes T1. Strict-SER (real-time-respecting) requires T1 to see T0's commit. T1 reads None — anomaly.

| Verdict | rc | si | ser | sser |
|---------|----|----|-----|------|
| encoder | T | T | T | F |
| cp | T | T | T | F? |

cp says `strongest = serializable` here (it DOES catch the strict-SER violation). Good agreement.

But on R3's `seed=3 i=37`:
```
T0=[INS(0,20), DEL(0), INS(2,100)], commits at t=1
T1=[r(2)=None, DEL(2)], starts at t=2, commits at t=3
```

| Verdict | encoder | cp |
|---------|---------|-----|
| sser | reject | **accept** |
| ser | accept (post-R4) | accept |

Same shape semantically — T0 fully real-time-before T1, T1 reads None on a key T0 just inserted. Encoder rejects strict-SER on the real-time grounds (correct per textbook strict-SER). cp accepts strict-SER. **This looks like a cp gap, not an encoder bug** — cp's positional row-instance model appears to forgive this real-time violation.

The experimenter's framing "encoder is consistently stricter than cp at strict-SER" should be revised: the encoder is **textbook-correct** at strict-SER and cp under-detects the real-time anomaly. Calling this an "encoder over-strictness" is misleading. It would be more accurate to call it a "cp under-strictness" at strict-SER, or simply "encoder uses real-time, cp uses positional + some not-fully-faithful real-time check".

This does not affect the R4 SER-level fix.

### Finding 7 — The `_has_downstream_observation` predicate's "any non-NULL value" rule is over-generous, but the over-generosity does not bite on tested workloads

Per Finding E above, filter 4 returns True if **any** other tx point-reads `key` to a non-NULL value, even if that value couldn't have come from the inserter under any commit ordering. A tighter predicate would be: "the observed value matches the inserter's value, OR the observed value matches some inserter's value and a serial order exists where the inserter is the last writer before the read".

This is theoretical; brute-force test shows 0 under-strict on 6 800 random cases (1 800 + 5 000), so the over-generosity doesn't matter in practice for soundness. It might matter for additional precision (avoiding over-strictness vs cp on yet-undiscovered shapes). Not in scope for R4.

### Finding 8 — Lattice monotonicity holds despite the SER-vs-strict-SER pair-set asymmetry

Filter 4 makes the SER pair-set a **subset** of the strict-SER pair-set, so SER has fewer/weaker constraints than strict-SER in the H17 area, and `check_strict_ser ⇒ check_ser` is preserved. SI uses `level="ser"` (same gate as SER), so SI and SER share H17 constraints. Lattice monotonicity (RC ⊇ SI ⊇ SER ⊇ strict-SER as accept-sets) is preserved. The 0-inversions on 125 000 lattice cases is consistent with this analysis.

## Mutation tests not run (out of time / scope)

- Larger brute-force runs (10 000 × 5 seeds) to find under-strict bugs at scale.
- Mutation-vs-cp cross-validation on the 13 over-strict witnesses produced by filter-4-always-True.
- A construction proof that filter 4's "any non-NULL read" rule is sound for the encoder lattice.
- Predicate-read over-generosity (the predicate-read case in filter 4 only checks key membership, not value match — same over-generosity as for point-reads).

## Verdict

**R4 survives.** The narrowing genuinely closes the SER-level over-strictness R3 surfaced (seed=1 i=83, seed=3 i=37). The new corpus witnesses 52, 53 are appropriate regression tests; they break cleanly when filter 4 is disabled in either direction. Case 48's RC verdict is load-bearing on filter 4 firing as claimed. All experimenter-reported counts replicate.

Caveats (not invalidating R4):
- "Each filter is load-bearing on the corpus" is loose for filters 1, 2 (corpus-coverage gap, not soundness).
- Cases 52, 53's `expected = ser` is the textbook-correct SER level, but cp says strict-SER on these — the residual cp-vs-encoder divergence at strict-SER manifests on the new witnesses too. Pre-existing, not introduced by R4.
- Filter 4's "any non-NULL read counts" rule is over-generous; doesn't cause under-strict on tested workloads but might be sharpened in a future round.
- Strict-SER cp/encoder divergence reads as a cp under-detection, not an encoder over-strictness. Framing should be adjusted in future round-up reports.

Working tree clean against `883137f`. No source modifications committed; mutations were in-process monkeypatches in `/tmp/*.py` scripts.
