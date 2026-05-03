# Red-team review of E13 corpus result

## Methodology

Reproduced `scripts/e13_corpus.py -n 30 --seed 42` against
`jepsen_smt_redteam` (PostgreSQL 16, REPEATABLE READ). Headline matrix
reproduced exactly: 27 (Elle=strict-ser, E13=SI), 3 (Elle=SI, E13=SI).

Attacks (in order):
1. Inspect actual generated skeletons for diversity (D) and shape (G)
2. Hand-walk + brute-force serial enumeration of every history (A) —
   if E13 says "no serial order" but one exists, E13 is wrong
3. Synthesize known-serializable, known-SI-violating, RYOW-stale,
   classic G2 inputs and verify E13 returns the correct verdict (E, F, C)
4. Mutate the Elle bridge's option set (B, H): try defaults-only,
   `:wfr-keys?`-only, `:sequential-keys?`-only, and add
   `:linearizable-keys? :cyclic-versions?`

All Elle bridge mutations were restored and the original 27/3 was
re-confirmed at the end. Working tree on the relevant code is clean
(only an unrelated STATUS.md diff that pre-existed).

Backups used:
- `/tmp/e13corpus_redteam_classify.clj.bak`

## Mutations attempted

### Mutation A: hand-walk + brute-force serial enumeration of all 30 histories
- What I changed: wrote `/tmp/e13_redteam_brute.py` — for each (skeleton,
  observation), enumerate all 2! = 2 serial orderings of committed txs
  and check whether each tx's reads are consistent with the per-tx
  state at that point in the order (with read-your-own-writes).
- Hypothesis if conclusion is real: brute-force should also report
  "no serial order admits the reads" for all 30.
- Hypothesis if conclusion is artifactual: brute-force should find a
  serial order on at least some histories that E13 said are not
  serializable.
- What actually happened: brute-force found NO serial order for any
  of the 30 histories. Independent confirmation that the histories
  really are not serializable. I also hand-walked i=0, i=10, i=21
  (the simplest cases) and confirmed by hand.
- Verdict: **SUPPORTS_CONCLUSION** (on the SMT-vs-truth axis)
- Note: brute-force has access to the same observations E13 sees, so
  this is *not* an independent oracle; it just confirms there's no
  bug in E13's SAT solving. The deeper question is whether the
  underlying observations were validly captured, which is the
  framing-attack territory below.

### Mutation B: Elle option space (`:wfr-keys?` / `:sequential-keys?` / `:linearizable-keys?`)
- What I changed: in `scripts/elle_bridge/src/elle_bridge/classify.clj`,
  swapped the option map at the two `rw/check` call sites; rebuilt the
  uberjar and re-ran `e13_corpus.py -n 30 --seed 42` for each variant.
- Hypothesis if conclusion is real: result is roughly stable across
  Elle's option choices.
- Hypothesis if conclusion is artifactual: 27/3 collapses or flips
  depending on options.
- What actually happened:
  - `:sequential-keys? true :wfr-keys? true` (current/baseline): 27/30 strict-ser, 3/30 SI
  - `:sequential-keys? true :wfr-keys? true :linearizable-keys? true`: 27/30 strict-ser, 3/30 SI (same)
  - `:wfr-keys? true` only: 27/30 strict-ser, 3/30 SI (same)
  - `:sequential-keys? true` only (no `:wfr-keys?`): **30/30 strict-ser, 0/3 SI**
  - all options stripped (defaults only): **30/30 strict-ser, 0/3 SI**
- Verdict: **WEAKENS_CONCLUSION**
- Note: The 3 cases where Elle catches the cycle owe their detection
  *entirely* to `:wfr-keys? true`. Without it Elle says strict-ser on
  every history. The framing "E13 detects 27 cycles Elle misses, agrees
  on 3" is misleading because Elle could miss all 30 with a defensible
  default option set. The 27-vs-3 split is a property of one specific
  Elle configuration, not a fundamental Elle limitation. Conversely,
  the bridge's chosen options are also defensible (PG REPEATABLE READ
  does enforce per-key serial order on writes), but the team should
  state that the comparison is conditional on this option choice.

### Mutation C: read-your-own-writes patch
- What I changed: synthesized inputs in `/tmp/e13_redteam_mut_ef.py`:
  (i) one tx writes (k,100), reads k → expect 100; (ii) one tx writes
  (k,100) then writes (k,200) then reads k → expect 200, fail at any
  level if observed differs from latest preceding own-write.
- What actually happened: E13 correctly handles RYOW. Both correct
  observations classify SER; both stale observations classify
  read-committed only (and the explicit `s.add(BoolVal(False))` in
  `check_si` / `check_ser` short-circuits).
- Verdict: **SUPPORTS_CONCLUSION**

### Mutation D: symbolic-witness diversity
- What I changed: ran the same skeleton-generation loop as the corpus
  runner with seed=42 n=30, hashed each skeleton via `_hash_skeleton`.
- What actually happened: 30 generations, 23 distinct hashes. Two
  hashes appeared 3x (`6cda395b` at i=16,26,27; `afd5bb24` at
  i=21,22,28); three appeared 2x. The 12 duplicate runs reproduced
  exactly identical observations from PG, so they're identical data
  points end-to-end — same skeleton, same reads, same verdicts. The
  effective N is **23 distinct (skeleton, observation) pairs**, not 30.
- Verdict: **WEAKENS_CONCLUSION**
- Note: claiming "30 symbolic-witness skeletons" inflates the
  experiment size by ~30%. The headline ratio survives in spirit
  (E13 disagrees on ~21/23 distinct pairs), but the headline number
  itself is an overcount.

### Mutation E: known-serializable history sanity
- What I changed: hand-coded 4 trivially serializable histories
  (one-write-then-one-read; two-writes-then-two-reads; classic
  G2-shape but with T0→T1 read-from witness; serial with realtime).
- What actually happened: E13 returns `strict-serializable` for all
  four (or `serializable` if no realtime). No false negative on the
  SER side.
- Verdict: **SUPPORTS_CONCLUSION**

### Mutation F: SI-violating read-skew injection
- What I changed: T0 writes k=0=10, k=1=20; T1 reads k=0=0, k=1=20
  (read skew across a single tx — saw before-T0 for k=0 but post-T0
  for k=1).
- What actually happened: E13 returns `read-committed` only — SI is
  rejected as expected (no consistent snapshot).
- Verdict: **SUPPORTS_CONCLUSION**

### Mutation G: structural sanity of the corpus
- What I changed: for each generated skeleton, checked the structural
  predicate matching the requested target (write-skew: shared read +
  disjoint writes + cross-anti-deps both ways; g2-item: cross-anti-
  deps both ways + disjoint writes).
- What actually happened: 30/30 skeletons match their claimed shape.
  No "actually-serializable shapes accidentally classified".
- Verdict: **SUPPORTS_CONCLUSION**

### Mutation H: re-run with Elle's defaults
- What I changed: `(rw/check {:consistency-models [model]} elle-history)`
  — strip every other option; rebuild jar; re-run.
- What actually happened: **0/30 disagreements; Elle calls every
  history strict-serializable.**
- Verdict: **OVERTURNS** the framing of "E13 catches cycles Elle misses"
  if we read "Elle" as "Elle on its defaults". On its defaults, Elle
  is even more permissive than the bridge configuration. The 27-vs-3
  number is a function of the *bridge author's choice* of which Elle
  options to enable.
- Note: this is the strongest mutation; it shows the headline number
  is sensitive to a single boolean option (`:wfr-keys?`) in the
  bridge.

### Additional finding: the bridge serializes ALL ops as concurrent
- What I observed (not a mutation, just reading code): in
  `classify.clj::history->elle`, the bridge emits **all `:invoke` ops
  before any `:ok` ops** ("BEGIN every tx first, then COMMIT every tx").
  This deliberately discards the per-op real-time information the
  harness *does* collect. Result: Elle has no real-time clue that
  could disambiguate which tx's read happened before the other tx's
  write. The team's `realtime` rationale here is the harness DOES
  begin-all-then-commit-all, but the harness also records per-op
  start_ns / commit_ns that go unused on the Elle side. E13 uses them
  for strict-ser (`check_strict_ser`), Elle does not.
- Verdict: **WEAKENS_CONCLUSION**
- Note: the "Elle's dependency on graph-construction-from-evidence"
  framing in the conclusion glosses over the fact that the bridge
  actively *discards* evidence (per-op realtime) that Elle could use.
  Apples-to-apples would re-examine the comparison after either:
  (i) feeding Elle the per-op realtime info the harness collects, or
  (ii) running E13 with that info zeroed out.

## Bottom line

The technical correctness of E13's verdict on the 27 disagreements
**holds up**: brute-force serial enumeration over all observed
histories agrees with E13 that none are serializable. E13 also passes
hand-crafted sanity tests on serial, read-skew, RYOW, and classic G2
inputs. The "27 anti-dependency cycles" claim, in the sense of "no
serial order explains the observed reads," is correct.

But the **framing of the headline number is misleading** in three
distinct ways:

1. **N is inflated by ~30%.** 30 raw runs cover only 23 distinct
   (skeleton, observation) pairs; 12 records duplicate 5 underlying
   skeletons. Effective N is 23, not 30.

2. **"Elle misses 27" is option-conditional.** With `:wfr-keys? false`
   (or any subset that drops it), Elle calls *every* history
   strict-serializable. The 27-vs-3 split rests on the bridge author
   enabling exactly the option that lets Elle catch *some* of these
   cycles. If we stripped `:wfr-keys?`, the headline becomes "E13
   catches 30 cycles Elle misses" — even more dramatic, but for the
   wrong reason: it would compare E13 against a less-configured Elle.
   Conversely, the team could be accused of choosing the option set
   that maximizes the disagreement-with-E13-being-right framing.

3. **The bridge throws away per-op realtime evidence.** The harness
   collects start_ns / commit_ns per op and the SI-classifier
   (`check_strict_ser`) uses them. The Elle bridge serializes ops as
   "all invokes, then all completions," which gives Elle zero
   real-time disambiguation power. E13 has access to evidence Elle is
   denied. The "graph-construction-from-evidence" framing misdiagnoses
   the cause: it isn't graph algorithms vs constraint solving, it's
   that Elle is fed degraded evidence in this harness.

Aggregate verdict: **WEAKENS_CONCLUSION** on the framing; the SMT
verdicts themselves (which histories admit a serial order) are
correct.

## Recommended honest restatement

> On 23 distinct symbolic-witness skeletons (run as 30 trials with
> some duplication) executed against PostgreSQL REPEATABLE READ, E13
> classifies all 30 trials as snapshot-isolation. Elle, configured
> with `:sequential-keys? true :wfr-keys? true`, classifies 27 as
> strict-serializable and 3 as snapshot-isolation. Brute-force serial
> enumeration confirms E13's SI verdicts: none of the 30 histories
> admit a serial order consistent with observed reads.
>
> The disagreement is not a fundamental power gap between
> constraint-solving and graph-cycle algorithms. It is a function of
> two specific harness choices:
> (a) the Elle bridge enables `:wfr-keys?`; without it, Elle calls
>     every history strict-serializable (0/30 caught), and
> (b) the bridge feeds Elle a "BEGIN-all then COMMIT-all" projection
>     that discards the per-op realtime information the harness
>     records and that E13's strict-ser check exploits.
>
> A fair comparison would either feed Elle the same realtime evidence
> E13 uses, or restrict E13 to the same evidence Elle currently
> sees. The current corpus result demonstrates that E13 squeezes
> stronger conclusions out of a fixed evidence pipeline; it does not
> yet demonstrate a fundamental algorithmic gap.
