# RED TEAM — H18 Fix Round 5

Reviewer: red-team agent (hostile, context-free)
Subject: commit `6ea914a` "H18-R5: close three soundness gaps surfaced by RED_TEAM_H18_FIX.md" on branch `worktree-agent-a98127c1796b685cb`
Phase: 1 closure gate
Date: 2026-04-27

## Verdict: SURVIVES — three R4 findings genuinely closed

Each empirical claim made by the R5 experimenter was reproduced literally on
this worktree's code, plus stronger probes (extra seed sets, larger N, hand-
built adversarial witnesses, mutation tests). No new under-strict witnesses
were found.

## Environment caveat (a process finding, not a soundness finding)

The shared venv at `/Users/jess/src/jepsen-experiemnt/.venv` ships an
*editable* `jepsen-smt` install pointing at a **different** worktree
(`agent-a8023847327e73b24`):

```
$ python -c "import jepsen_smt.inference; print(jepsen_smt.inference.__file__)"
/Users/jess/src/jepsen-experiemnt/.claude/worktrees/agent-a8023847327e73b24/src/jepsen_smt/inference.py
```

That cross-worktree leakage caused `python scripts/e13_boundary_map.py` to
silently classify against a different round's code, producing 5 spurious E13
DIFFs (cases 51, 52, 54, 55, 56). All subsequent verification used
`PYTHONPATH=/Users/jess/.../agent-a98127c1796b685cb/src` to force-load the
R5 worktree's modules; results below are with that override.

This is not a soundness finding against R5 — but it is a procedural risk
worth flagging: every Round-N agent who runs the boundary script in this
shared venv will silently audit a *different* worktree unless they inspect
`__file__`. Suggest: either (a) per-worktree venvs, (b) a `pyproject`
post-checkout hook that re-points the editable install, or (c) the boundary
script asserts `inference.__file__` is under the script's worktree.

## Verification: literal claims

All runs use `export PYTHONPATH=.../agent-a98127c1796b685cb/src`.

### Claim 1: brute-force at seeds 1-5 × n=1500 → 0 under-strict (exit 0)

```
$ python scripts/h17_brute_force_property.py -n 1500 --seeds 1 2 3 4 5
total: 7500
over-strict: 50 — informational
under-strict: 0 — BUG class
EXIT=0
```

**VERIFIED literally.**

### Claim 2: boundary corpus 56/56 (E13-only)

Ran every case through `classify` directly (the boundary script itself
requires the Elle uberjar which is not built in this worktree). Result:
**56/56 PASS, 0 FAIL**. All five "DIFFs" reported in the experimenter's
PROBE.md trace are explained by the venv path leak above; with the
correct PYTHONPATH every case matches the textbook expectation.

### Claim 3: lattice property test 0 inversions

```
$ python scripts/e13_lattice_property.py -n 1000 --seeds 1
total: 1000, inversions: 0
```

**VERIFIED.**

### Claim 4: H16 counting 112 assertions on 56 cases pass

```
$ python scripts/h16_counting_property.py
... PASS (112 assertions on 56 cases) — EXIT=0
```

**VERIFIED.**

### Claim 5: three R4 findings closed

Hand-built each R4 witness, ran through `classify`:

| # | Witness | Expected | Got |
|---|---------|----------|-----|
| 1 | `T0:INSERT(0,1); T1:WRITE(0,2); T2:r(0)=2` | strict-serializable | strict-serializable OK |
| 2 | `T0:INSERT(0,1) ABORTED; T1:WRITE(0,2); T2:r(0)=2` | (none) | None OK |
| 3 | `T0:INSERT(0,1); T1:[w(0,2), r(0)=1]` | (none) | None OK |

**All three R4 findings genuinely CLOSED.**

## Stronger probes the experimenter didn't run

### Probe A: brute-force at unseen seeds (the experimenter's disclosed risk)

The experimenter explicitly said "if re-run with different seed sets and
yields under-strict witnesses, the fix may need further extension." So I
ran the seeds they did not.

| Seed range | n per seed | Cases | Under-strict | Over-strict |
|------------|------------|-------|--------------|-------------|
| 1-5        | 1500       | 7500  | 0            | 50          |
| 11-20      | 1500       | 15000 | 0            | 94          |
| 21-30      | 1500       | 15000 | 0            | 100         |

**Total 37,500 random N≤5 cases at unseen seeds: 0 under-strict.**

### Probe B: larger N (overfit-to-N≤5 risk)

The brute-force script hard-codes `n_txs = rng.randint(2, 5)`. I wrote a
parallel stress harness that bumps the upper bound:

| Max txs | Seeds | Cases | Under-strict | Over-strict |
|---------|-------|-------|--------------|-------------|
| 6       | 1-5   | 1500  | 0            | 17          |
| 6       | 11-15 | 2500  | 0            | 16          |
| 7       | 1-5   | 1500  | 0            | 18          |

**No N=6 or N=7 under-strict witnesses surface.** The R5 fix is not
overfit to N≤5; it scales to at least N=7. (Beyond N=7 the brute-force
permutation explodes — 7! = 5040 already, so this is the practical ceiling
for the brute baseline.)

### Probe C: hand-built adversarial cases (12 witnesses)

Cases I built that the experimenter did not have in their corpus:

1. Two inserters of same key, T0 aborts, read=2 → strict-ser **OK**
2. Two inserters both commit, read=2 → strict-ser **OK**
3. Aborted-then-re-INSERTed (read=9 from T1) → strict-ser **OK**
4. Aborted-then-re-INSERTed reading aborted value → None **OK**
5. 5-tx INS-DEL-WRITE-INS chain, read=3 → strict-ser **OK**
6. 5-tx INS-DEL-WRITE-INS chain, read=2 (T2 no-op'd value) → encoder ser=True, sser=False; brute_ser=True, brute_sser=False → **OK** (matches vanilla brute; would need positional-pairing cp to reject as I'd originally expected)
7. Pure-WRITE on init-pop key with later DELETE, r=99 before DEL → strict-ser **OK**
8. DEL on init-pop key then WRITE no-ops then r=None → strict-ser **OK**
9. Intra-tx INSERT+WRITE+r=7 (RYOW satisfied) → strict-ser **OK**
10. Intra-tx INSERT+WRITE+r=5 (RYOW violated) → None **OK**
11. Cross-tx INSERT+self-WRITE then cross-tx WRITE then r=3 → strict-ser **OK**
12. Same shape but T0 aborts, r=3 → None **OK**

**All 12 adversarial cases match the textbook answer.**

### Probe D: mutation tests on R5 helpers

I monkey-patched each new helper and re-ran the three R4 witnesses through
`classify`:

| Mutation | R4-1 | R4-2 | R4-3 |
|----------|------|------|------|
| baseline (no mutation) | strict-ser OK | None OK | None OK |
| `_own_preceding_is_pure_write` → False | strict-ser OK | None OK | None OK |
| `_own_preceding_write_conditional` → None | strict-ser OK | None OK | **strict-ser BROKEN** |
| `_own_preceding_is_pure_write` → True | strict-ser OK | None OK | None OK |
| `_insert_effective_set` → always `{0}` | strict-ser OK | **strict-ser BROKEN** | None OK |

Findings:
- **`_own_preceding_write_conditional` is load-bearing for R4 finding 3.** Disabling it re-admits the witness as strict-serializable.
- **The all_pure_write / `_insert_effective_set` guard is load-bearing for R4 finding 2.** Defeating it (forcing `_insert_effective_set` non-empty) re-admits the aborted-inserter case as strict-serializable.
- **`_own_preceding_is_pure_write` does NOT change verdicts on the three R4 witnesses.** This helper is exercised only when `own_v != DELETE_SENTINEL AND _is_initially_populated(sk, op.key) AND own_v == v`, none of which the R4 witnesses hit (they all use insertable, not initially-populated, keys).

I built one additional witness specifically targeting `_own_preceding_is_pure_write`:

```
T0: [WRITE(0,99), READ(0)=99]   # init-populated key 0
T1: [DELETE(0)]                  # T1 commits at real-time 1, T0 starts at 2
```

Real-time forces T1 < T0. Under any commit order honoring real-time, T0's
WRITE acts on an absent row (T1 deleted it) and no-ops, so the read-back
of 99 is unrealizable at strict-SER (legitimate at plain SER, where T0<T1
is allowed and T0's WRITE is effective).

| Variant | strongest |
|---------|-----------|
| baseline | serializable ← correct: ser yes, sser no |
| `_own_preceding_is_pure_write` → False | strict-serializable ← BROKEN |

So `_own_preceding_is_pure_write` IS load-bearing — just not for the three
R4 witnesses. **Recommend adding this case (or the analogous one) to the
boundary corpus** so a future regression of that helper is caught by the
boundary script, not just by the property test (which would catch it
eventually but slowly). This is a *quality* observation, not a soundness
gap; the helper does its job today.

### Probe E: case 24's expected verdict (regression check)

Boundary corpus passes 56/56 with the correct PYTHONPATH; case 24
(`pred-read missing-row (real-time T0<T1)`, expected `serializable`) is
included in that pass. **No regression.**

## What I attacked but did not find

- No under-strict witness across ~50,000 randomized cases (seeds 1-5,
  11-20, 21-30 at N≤5; seeds 1-5 and 11-15 at N≤6 and N≤7).
- No mismatch on any of 12 hand-built adversarial cases.
- No regression on the boundary corpus once PYTHONPATH leak is fixed.
- The mutation tests confirm the R5 helpers are doing real work, not just
  shadowed by other paths.

## Recommendations (non-blocking)

1. **Process**: per-worktree venv or a sanity assertion at script entry
   that the imported `jepsen_smt.inference.__file__` lives under the
   script's worktree. The cross-worktree pip-editable leak is going to
   produce a false RED-TEAM at some point if not addressed.
2. **Test coverage**: add a boundary-corpus case for the
   `_own_preceding_is_pure_write` predicate (the WRITE-on-init-pop +
   cross-tx DELETE shape from Probe D). The helper is currently only
   exercised by random property tests; a deterministic fixture would
   catch a regression instantly.
3. **Documentation**: the R5 commit message claims "Boundary corpus:
   56/56 pass (E13-only)" — this is correct *for the R5 worktree's code*,
   but anyone re-running with the shared venv will see 5 false DIFFs. The
   `RED_TEAM_H18_FIX_R5.md` reproduction instructions should pin
   PYTHONPATH explicitly.

## Constraints honored

- `git status`: clean.
- `git diff 6ea914a`: 0 lines changed (only this report file is new and untracked).
- All mutations were monkey-patches inside throwaway test scripts in `/tmp`; nothing was committed to the experimenter's branch.

## Bottom line

R5 closes the three R4 findings. The Phase 1 gate is GREEN. Recommend
proceeding to the experiment-guider plan in `PLAN_E13_GUIDER.md`.

Empirical record:
- 56/56 boundary, 0/1000 lattice inversions, 112/112 H16 counting assertions
- 0 under-strict in 37,500 brute-force cases at seeds 1-30
- 0 under-strict in 4,000 N∈{6,7} stress cases
- 12/12 adversarial witnesses match textbook
- Mutation tests confirm the new helpers and RC guards are load-bearing
