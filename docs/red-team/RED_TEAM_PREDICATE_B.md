# Red-Team Review: Predicate-Pipeline Fidelity (Agent B)

**Date:** 2026-04-23
**Files mutated (and restored):** `src/jepsen_smt/harness.py`, `src/jepsen_smt/oracle.py`
**DB used:** `jepsen_smt_redteam` (Postgres)
**Final state:** `git diff` empty for both files (verified).

## Summary

| Conclusion | Verdict |
|---|---|
| 1. Harness records `obs.predicate_reads` correctly | **SUPPORTS_CONCLUSION** (with one safety caveat) |
| 2. `_detect_phantom_read` correctly flags phantoms | **WEAKENS_CONCLUSION** (false-negatives on semantically-equal predicates) |
| 3. BEGIN-all-then-COMMIT-all genuinely cannot drive phantoms | **SUPPORTS_CONCLUSION** (limitation is real) |
| 4. Phantom is correctly distinguished from write-skew/G2/etc. | **SUPPORTS_CONCLUSION** (precedence is sound) |

## Findings

### 1. Conclusion 1 — Harness fidelity: SUPPORTS_CONCLUSION (with caveat)

The harness correctly populates `obs.predicate_reads[(tid, op_idx)]` on both SQLite and PostgreSQL paths.

- **Empty result sets are stored.** Both SUTs record `obs.predicate_reads[(0, 0)] = []` when the predicate matches no rows. Verified by direct test, then by mutation (`if rows: obs.predicate_reads[…] = rows` — mutation made `(0,0) not in obs.predicate_reads`, confirming the production code stores even empty lists).
- **Point reads vs predicate reads are not conflated.** A skeleton with `r, pr, r` produces `obs.reads = {(0,0): 0, (0,2): 0}` and `obs.predicate_reads = {(0,1): [...]}`. No leakage either way.
- **Aborted-tx predicate reads are NOT cleared.** A tx with `Op.pr(...)` followed by `Op.abort()` leaves `obs.predicate_reads[(0, 0)]` populated even though `obs.aborted[0] = True`. Whether this is correct depends on downstream consumers; `_detect_phantom_read` defensively skips aborted txs (`if obs.aborted.get(tid, False): continue`), so the stale entries don't cause a false phantom positive. But it's worth flagging as an under-specified contract.

#### Caveat — SQL injection (real bug, separate from inference fidelity)

`predicate_to_sql` (model.py:71) uses Python f-string interpolation of predicate values directly into the SQL — no parameterization, no quoting. Demonstrated injection on Postgres against `jepsen_smt_redteam`:

```python
mal = ("eq", "v", "0 UNION SELECT 9999, 9999")
# Generated SQL: SELECT k, v FROM kv WHERE v = 0 UNION SELECT 9999, 9999 ORDER BY k
sk = Skeleton(transactions=[Transaction(0, [Op.pr(mal)])], n_keys=2)
obs = run_postgres(sk)
# obs.predicate_reads[(0,0)] = [(0,0), (1,0), (9999, 9999)]   <-- fabricated row
```

The fabricated row `(9999, 9999)` is not in `kv`. SQLite's `Connection.execute()` rejects multi-statement strings, so a literal `; DROP TABLE` would error out (sqlite layer defense, not the harness's), but UNION-style injection works on both backends. A non-string-typed predicate (`("eq", "v", 5)` with int) is safe; the bug surfaces only with string-valued predicates, which the current `Predicate` type signature doesn't forbid.

`kv_canary` table created in the redteam DB before the test was still present and correct after — destructive injection was not attempted, only fabrication of rows.

This does **not** invalidate the central inference claims (the inference oracle uses synth observations and well-typed predicates) but it is a real harness bug that should be fixed (parameterize, or whitelist int-only values, or quote strings).

### 2. Conclusion 2 — Phantom detector correctness: WEAKENS_CONCLUSION

The detector is correct for the cases the team exercises, but I found two real false-negative classes:

**False negative: semantically-equal predicates with different tuple content.**

```python
T0 = [pr(("eq",  "v", 5)),
      pr(("range", "v", 5, 5))]   # same row-set, different tuple
# rows differ between the two reads -> SHOULD flag phantom; detector returns None.
```

```python
T0 = [pr(("in_set", "v", (1, 2))),
      pr(("in_set", "v", (2, 1)))]   # same set, different tuple ordering
# rows differ between the two reads -> SHOULD flag phantom; detector returns None.
```

The detector compares predicates with `pred_i != pred_k` on raw tuple equality. Anyone who builds an `in_set` predicate by sorting one site and not the other will produce undetected phantoms. For the current campaigns (which always use canonical predicates), this is a latent bug, but it is a real correctness gap.

**Correctly handled cases:**
- Same set, different row ordering between the two reads (PG's `ORDER BY k` already canonicalizes) — detector correctly does not flag.
- Three predicate reads where only the third differs — detector correctly flags pair (0,2).
- Phantom in an aborted tx — detector correctly skips (by design).
- Missing observation for one of the predicate reads (`predicate_reads.get((tid, j))` returns `None`) — detector skips that op-pair.

### 3. Conclusion 3 — Phantom-driver impossibility: SUPPORTS_CONCLUSION

I tried hard to drive a real phantom against PG-RC with the existing harness:

| Attempt | Result |
|---|---|
| `T0=[pr,pr,pr]` (3x), `T1=[w(0,42), w(1,42)]`, RC | All three predicate reads return `[]`. |
| 20 trials, same skeleton | 0 phantoms detected. |
| `T0=[pr]*10`, `T1=[w(0,42), abort]` | All 10 reads see `[]`. |
| Short T1 (1 op), long T0 (5 reads), RC | All reads see `[]`. |

The reason is structural: the driver's commit phase (`for tid: conns[tid].commit()`) runs only **after** every round of every tx has executed. A predicate read in T0 round-N can never see T1's writes because T1 has not yet committed. The only way an in-flight write becomes visible to a concurrent reader at any RC SUT is via `COMMIT` — and the harness defers all commits to the end. The "BEGIN-all-then-COMMIT-all" caveat is real and not exaggerated. Synth-only validation of E13 stands.

Even constructing skeletons with explicit `Op.abort()` for T1 doesn't help: aborting T1 mid-way doesn't make its writes visible (rollback discards them).

### 4. Conclusion 4 — Phantom vs other anomalies: SUPPORTS_CONCLUSION

`classify` runs detectors in this order: G1a → phantom-read → write-skew → G2-item → lost-update.

- **Pure phantom** (no overlap with other anomalies): correctly returns `PHANTOM_READ`.
- **Skeleton that exhibits BOTH phantom and G2-item** (T0:r(0),pr,pr,w(1) / T1:r(1),w(0)): returns `PHANTOM_READ`. Disabling phantom detection (mutation) makes the same observation classify as `G2_ITEM` — confirming the precedence is what places phantom first. Whether phantom-first is "semantically right" is debatable: a phantom in one tx is independent evidence of an anomaly in addition to the cycle, so reporting phantom is at least defensible.
- **Pure write-skew vs G2-item:** `_detect_write_skew` requires `shared_reads`; if the skeleton has none (e.g. T0 reads x, T1 reads y), G2-item handles it. The skeleton I constructed (T0:r(0)w(1), T1:r(1)w(0)) has empty `shared_reads`, so it correctly classifies as `G2_ITEM`, not write-skew. So write-skew vs G2-item is consistently distinguished.
- **Different predicates, different result sets** (legitimate, not a phantom): correctly NOT flagged.

## Mutation log (all restored)

1. `harness.py`: replaced `obs.predicate_reads[(tid, op_idx)] = rows` with `if rows: obs.predicate_reads[…] = rows` (sqlite path). Confirmed empty-set storage IS production behavior. Restored.
2. `oracle.py`: replaced phantom-detection block with `pass`. Confirmed precedence: phantom-detector runs BEFORE write-skew/G2-item. Restored.

Final `diff` against `/tmp/B_redteam_*.bak`: clean for both files.

## Concrete bugs surfaced

1. **SQL injection in `predicate_to_sql` for string-typed values** (model.py:71-90, exploited via harness.py:299, 319). Fix: parameterize, or restrict `Predicate` value to int.
2. **False-negative phantom detection on semantically-equal but tuple-unequal predicates** (oracle.py:234). Specific cases: `eq` vs single-element `range`; `in_set` with differently-ordered tuples. Fix: canonicalize predicates before equality comparison, or compare match-sets symbolically.
3. **Aborted-tx predicate reads remain in `obs.predicate_reads`** (harness.py:301, 321). Not currently exploited because the detector ignores aborted txs, but the contract should be documented or the entries cleared on abort.

## Verdict

- Conclusion 1 (harness fidelity): **SUPPORTS_CONCLUSION** — caveat: SQL injection is a real safety bug, orthogonal to inference fidelity.
- Conclusion 2 (detector correctness): **WEAKENS_CONCLUSION** — has demonstrated false-negative classes.
- Conclusion 3 (phantom-driver limitation): **SUPPORTS_CONCLUSION** — limitation is real and structural; synth-only E13 validation is the right call.
- Conclusion 4 (anomaly distinction): **SUPPORTS_CONCLUSION** — precedence is sane.
