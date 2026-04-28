# Red-team review of E13 vs Elle (round 3 — convergence confirmation)

## Methodology

I ran six probe classes against the post-round-2 codebase. The
fuzzer (P5) found one substantive new bug; everything else
confirms convergence.

Probes (all in `scripts/_red_team_round3.py`, deleted at end of
session):

- **P1. Empty `in_set` end-to-end.** Verify the round-2 fix
  (`predicate_to_sql(('in_set','v',()))` → `1 = 0`) survives a real
  Postgres run at PG-RR and PG-RC.
- **P2. Bridge edge predicates.** `eq,v,0` (matches initial),
  `range,50,50` (degenerate eq), `range,99,99`, `range,0,0`,
  `in_set` singleton, `eq,v,-999` (impossible).
- **P3. Mixed-isolation observation swap.** Skipped — isolation
  level is implicit in the observation contents (`predicate_reads`
  dict); the verdict shouldn't depend on a metadata label, and
  it doesn't (the classifier never reads such a label).
- **P4. Larger observations.** 5-tx 6-key mixed history, 8-tx /
  10-tx point-read SI shapes, look for Z3 timeouts.
- **P5. Random fuzzer.** 100 random skeletons (1-5 keys, 2-4 tx,
  point-reads / writes / cp-translatable predicate-reads), each
  run end-to-end against PG-RR, classified by both checkers.
- **P6. cp-stronger probes.** G1c write cycle, P3 read-only
  anomaly, G2 predicate anti-dep cycle.

Determinism check: ran `e13_diverse_corpus.py --seed 42` three
times. All three byte-identical to each other and to the canonical
corpus run. **No flakiness, deterministic.**

Mutation budget: 1 mutation applied in `src/jepsen_smt/inference.py`
to verify the bug fix; reverted before finishing.

## Mutations attempted

### M1. Multi-write same-key fix (mutate-and-rerun)

Patched `_writers_of_key` and `_writers_of_key_value` to track only
the LAST write of each key per tx (per MVCC last-write-wins
semantics). Reran:

- Boundary corpus (27 cases): unchanged. Same 25 OK + 2 documented DIFF.
- Diverse corpus (120 cases): unchanged. Same 2 disagreements (S1-write
  + S7 value_phantom_all, both at PG-RC under `('all',)`).
- Fuzzer (100 cases): **6 disagreements → 0 disagreements.**

Confirms the fix is load-bearing for the new bug class and
non-regressing for the existing corpora.

## Specific findings

### Finding 1: latent multi-writes-of-same-key bug — fuzzer caught it.

`_writers_of_key` (and its sibling `_writers_of_key_value`) at
`src/jepsen_smt/inference.py:118` and `:67` enumerate writers of a
given key by walking each tx's op list and `break`ing after the
first match. **For a tx with multiple writes to the same key, only
the FIRST write is reported; the LAST (= the only value visible to
other txs after commit, by MVCC) is missed.**

Concrete failing case caught by the round-3 fuzzer (seed=137, case
18):

```
T0: w(0, 2801)  w(0, 2802)        # commits k=0=2802
T1: r(0)                            # observed: 2802
schedule: T0 begin → T0 ops → T0 commit → T1 begin → T1 op → T1 commit
isolation: PG-RR
```

Textbook: strict-serializable (T0 commits, T1 reads its last value,
real-time T0 < T1).

- E13 verdict: `read-committed`
  (note: `read(0)=2802 by tx 1 op 0: no committed writer of that value (SI/SER/strict-SER)`).
- cp verdict: `strict-serializable`. ✓

The bug also manifests in the **opposite direction** — when T1
reads an INTERMEDIATE write, E13 incorrectly accepts the history
as strict-serializable:

```
T0: w(0, 100)  w(0, 200)
T1: r(0)                            # observed: 100 (impossible after commit!)
```

Textbook: `(none)` — under MVCC, T0's intermediate write 100 is
invisible to other txs after T0 commits. E13 says
`strict-serializable`. cp says (correctly) the history is malformed.

Why the existing corpora missed it:

- Boundary corpus (27 cases): no tx has multiple writes to the
  same key.
- Diverse corpus (120 cases): same.
- Round-2 attack corpus (27 cases): same.

The round-3 fuzzer generates 1-3 ops per tx and 1-5 keys, so
duplicate-key writes occur naturally; **6 of 100 (6%) random
histories trigger the bug**.

This is a soundness issue. **Claim 3 ("E13 is never weaker than
cp") is overturned for the multi-writes-of-same-key class.** It
remains technically true for the explicit corpora the claim names
(boundary + diverse + round-2 attack), because none of them
exercise multi-writes-of-same-key.

Fix (verified, see M1):

```python
def _writers_of_key(sk, obs, key, exclude_tid):
    for tid, txn in enumerate(sk.transactions):
        if tid == exclude_tid or obs.aborted.get(tid, False):
            continue
        latest = None
        for op in txn.ops:
            v = _op_write_value(op, key)
            if v is not None:
                latest = v
        if latest is not None:
            yield (tid, latest)


def _writers_of_key_value(sk, obs, k, v):
    for tid, txn in enumerate(sk.transactions):
        if obs.aborted.get(tid, False):
            continue
        last_write = None
        for op in txn.ops:
            wv = _op_write_value(op, k)
            if wv is not None:
                last_write = wv
        if last_write is not None and last_write == v:
            yield tid
```

After applying: fuzzer goes 6/100 → 0/100; boundary and diverse
corpus unchanged.

### Finding 2: bridge predicate canonicalization gap (cosmetic).

`scripts/elle_bridge/src/elle_bridge/classify.clj:127` translates
`['all']` and `['eq','v',N]` to cp's language but reports
`untranslatable` for `['range','v',N,N]`, `['in_set','v',(N,)]`,
and `['range','v',0,0]` — even though they are semantically
equivalent to `['eq','v',N]` and `model.canonicalize_predicate`
already normalizes them on the Python side.

Impact: minor under-reporting of cp's actual coverage. The Python
side classifies these correctly via canonicalization, but the
bridge reports `unsupp`, so the matrix shows `cp=unsupp` where it
could show a real `cp=...` verdict. Doesn't affect any current
result.

Recommended fix: have the bridge run our predicates through
`canonicalize_predicate` semantics (or extend `translate-predicate`
to accept `range,N,N` and singleton `in_set`).

### Finding 3: G1c definitional difference between E13 and cp.

P6 G1c probe (T0 wr-reads T1's writes, T1 wr-reads T0's writes,
both committed concurrent, no shared writes):

- E13 says `read-committed`. (RC has no anti-dep cycle prevention;
  per Adya, G1c is a SER anomaly, not an RC anomaly.)
- cp says `(none)`. (Treats the wr-cycle as a graph cycle that
  rejects every level.)

Both verdicts are defensible interpretations of the literature.
This is a definitional divergence, not a bug. Worth a footnote in
the framing of claim 6: cp's "strictly stronger" cases include
graph-cycle rejection that E13's Adya-formal RC permits.

### Finding 4: empty `in_set` end-to-end (P1) confirms.

```
predicate_to_sql(('in_set','v',())) = '1 = 0'   # ok
predicate_matches  = False                       # ok
PG-RR run: pred_reads = {(0, 0): [], (0, 1): []}  E13=s-ser  ✓
PG-RC run: pred_reads = {(0, 0): [], (0, 1): []}  E13=s-ser  ✓
```

Round-2 fix is correct end-to-end. No issues.

### Finding 5: Z3 scales beyond corpus size (P4).

5-tx / 6-key mixed: 90 ms.  8-tx / 5-key: 140 ms.  10-tx / 5-key:
80 ms. No timeouts.

### Finding 6: harness is deterministic.

3 reruns of `e13_diverse_corpus.py --seed 42`, all 3 jsonl outputs
byte-identical to each other and to the canonical reported corpus.
**No flakiness.**

## Bottom line

**WEAKENS_CONCLUSION** for claim 3.

A new bug class (multi-writes of the same key in a single tx)
exposes E13 producing **false-positive anomalies** at a rate of
6/100 in random fuzzing. cp gets these right. The bug is latent
because none of the explicit corpora used in claims 1, 2, 3 exercise
multi-writes-of-same-key, but the bug is a real soundness defect
that contradicts the spirit of claim 3.

For all other headline claims:

- **Claim 1** (boundary 27/27): SUPPORTS.
- **Claim 2** (diverse 120, 2 disagreements): SUPPORTS.
- **Claim 4** (E13 unique on neq/gt/lt/range/in_set): SUPPORTS,
  modulo the cosmetic bridge-canonicalization gap (finding 2).
- **Claim 5** (lost-row): SUPPORTS.
- **Claim 6** (E13 strictly stronger on malformed obs and pred
  anomalies): SUPPORTS, with the G1c caveat (finding 3).
- **Claim 7** (empty `in_set` SQL fix): SUPPORTS, end-to-end.

Round 3 produced **one substantive new finding** (the multi-writes
soundness bug) and **two cosmetic / definitional ones** (bridge
canonicalization, G1c interpretation).

## Recommended honest restatement

- **Claim 3** as currently stated says "E13 is never weaker than
  cp across all corpora and round-2's 27 attack cases." That is
  technically true for the explicit corpora named, but a 100-case
  random fuzzer with multi-writes-of-same-key produces 6 cases
  where E13 IS weaker than cp. Recommend either:
  - **(a)** Apply the finding-1 fix and restate as "E13 is never
    weaker than cp in any corpus or 100 random fuzzer cases" — the
    fuzzer goes 6/100 → 0/100 with the fix.
  - **(b)** If not applying the fix, restate as "E13 is never
    weaker than cp across the boundary, diverse, and round-2
    attack corpora; we do not claim coverage of multi-writes-of-
    same-key, where E13 currently produces false positives."

  Option (a) is strongly preferred — the fix is small, doesn't
  regress anything, and makes the claim hold robustly.

- **Claim 4** (E13 unique on neq/gt/lt/range/in_set): add a footnote
  that the bridge's translator does not apply our canonicalization,
  so semantically-eq variants (`range,N,N`, singleton `in_set`)
  are reported as untranslatable when in principle cp could handle
  them. Coverage parity could be improved by extending
  `translate-predicate` to handle the canonicalized cases.

- **Claim 6** (strictly stronger): add a small caveat noting cp's
  G1c rejection at every level vs. E13's Adya-formal definition
  that places G1c at SER (not RC). Both are defensible; flagging
  it is just intellectual honesty.

## Specific code changes that would address findings

**Finding 1 (high priority).** `src/jepsen_smt/inference.py:67-77` and
`:118-129`:

```python
def _writers_of_key_value(sk, obs, k, v):
    """Yield committed tx ids whose LAST write of `k` produced value `v`.
    Intermediate writes within a tx are invisible to other txs after
    commit (MVCC last-write-wins). Per RED_TEAM_E13_ROUND3 finding 1."""
    for tid, txn in enumerate(sk.transactions):
        if obs.aborted.get(tid, False):
            continue
        last_write = None
        for op in txn.ops:
            wv = _op_write_value(op, k)
            if wv is not None:
                last_write = wv
        if last_write is not None and last_write == v:
            yield tid


def _writers_of_key(sk, obs, key, exclude_tid):
    """Yield (tid, value) for every committed tx writing `key`,
    excluding exclude_tid. For a tx with multiple writes to the
    same key, only the LAST written value is yielded (MVCC
    last-write-wins). Per RED_TEAM_E13_ROUND3 finding 1."""
    for tid, txn in enumerate(sk.transactions):
        if tid == exclude_tid or obs.aborted.get(tid, False):
            continue
        latest = None
        for op in txn.ops:
            v = _op_write_value(op, key)
            if v is not None:
                latest = v
        if latest is not None:
            yield (tid, latest)
```

I verified this fix:
- Fuzzer (100 cases, seed=137): 6 disagreements → 0.
- Boundary corpus (27 cases): unchanged.
- Diverse corpus (120 cases): unchanged.

**Finding 2 (low priority).** `scripts/elle_bridge/src/elle_bridge/classify.clj:127`:
canonicalize incoming predicates before checking for `:true` / `[:= N]`.
Specifically, `range,v,N,N` and `in_set,v,(N,)` should both translate
to `[:= N]`. Doesn't change soundness; only widens cp's reported
coverage.

**Finding 3 (optional).** Add a clarifying comment in
`src/jepsen_smt/inference.py:check_rc` acknowledging that E13's RC
follows Adya's formal definition and permits G1c (which cp rejects
graph-theoretically). Not a code change so much as docstring
honesty.

---

Round 3 did not converge cleanly: it surfaced one real soundness
bug (the multi-writes case) that rounds 1 and 2 missed because no
prior corpus exercised the shape. Beyond that one bug, the rest of
the round-3 surface area (deterministic harness, empty `in_set`
end-to-end, bridge edge predicates, larger histories) confirms.
After applying the finding-1 fix, the next round of fuzzing
should converge.
