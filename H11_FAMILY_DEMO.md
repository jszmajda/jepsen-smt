# H11 Family-of-DSGs Demonstration

**Hypothesis (verbatim from HYPOTHESES.md):** *For predicate-bearing
histories, the relevant object is the family-of-DSGs implied by
candidate invisible-version assignments, not a single DSG.*

A small history where two invisible-version assignments yield DSGs
with *different cycle structure*; E13's existing encoding admits
both as a single family; the distinction is operationally useful.

## The history

Universe: key 0 initially populated at `0`; key 1 insertable
(comes into being only via INSERT).

```
T0:  pr(v < 100)         # predicate read
     w(0, 1)
T1:  insert(1, 50)
T2:  delete(1)
     r(0)
```

Observation:

```
T0's predicate-read returns [(0, 0)]   <- key 1 missing from result
T2's r(0) returns 0                    <- pre-T0-write value
```

## Two invisible-version assignments

The missing row for key 1 in T0's result has two interpretations,
both externally indistinguishable:

- **A — key 1 unborn at T0's snapshot.** T0 precedes T1's commit;
  the (1, 50) row would have matched (50 < 100) but didn't exist yet.
- **B — key 1 dead at T0's snapshot.** T1's insert and T2's delete
  both committed before T0 started; key 1 was already absent.

## DSG edge sets, side-by-side

Two edges hold *in either assignment*:

```
e1:  T1 → T2     (T1 inserts key 1; T2 deletes it; commit T1 ≺ T2)
e2:  T2 → T0     (T2 read key 0 = 0; T0 wrote key 0 = 1; T2 anti-dep T0)
```

The third edge is *assignment-dependent* — and it changes the cycle
structure:

| | Assignment A: key 1 unborn | Assignment B: key 1 dead |
|---|---|---|
| Predicate-induced edge | `T0 →p T1` (T0 read first; T1 would have changed match set) | `T2 →p T0` (T0 reads-from T2's delete via absence) |
| Edges | { T1→T2, T2→T0, **T0→T1** } | { T1→T2, T2→T0 } |
| Cycle? | **YES**: T0 → T1 → T2 → T0 | NO: linear order T1 ≺ T2 ≺ T0 |
| SER verdict on this DSG | UNSAT | SAT |

These are DSGs with materially different cycle structure on the *same*
observation — the H11 thesis.

## E13's verdict + sanity checks

`scripts/h11_family_demo.py` runs three observations:

1. **Ambiguous** (above): E13 reports **strict-serializable PASS**.
   It finds DSG-B; DSG-A is silently masked inside the disjunction at
   `inference.py:861-893` (`check_ser`'s `non_matching_options`
   branch is precisely `unborn` ∨ `non-matching value` ∨ `delete` —
   a symbolic representation of all valid invisible-version
   assignments).
2. **A-forced** (T1 reads-from T0; T2 reads T1's row 50): pins
   T0 ≺ T1 ≺ T2 while preserving T2's anti-dep on T0, leaving only
   DSG-A. E13 reports **SER FAIL** with note `serializable: no
   serial order explains the reads` — the cycle is exposed.
3. **B-anchored** (4th tx T3 observes the post-state): pins
   T1 ≺ T2 ≺ T0 ≺ T3, only DSG-B feasible. E13 reports **SER PASS.**

Verdicts (1) and (3) agree externally, but the underlying DSGs differ.
The family containing both is qualitatively richer than either DSG.

## Why this matters operationally

Three questions a single-DSG verdict cannot answer:

**Q1. Did the user observe a phantom write-skew?** DSG-A is the
canonical phantom-anomaly DSG (T0 reads predicate, misses a matching
row, writes on incomplete view). Whether the trace realises that
anomaly depends on which interpretation is correct. The ambiguous
single-DSG verdict says "serializable" and moves on.

**Q2. Is the workload coverage-light?** If the family contains a
cyclic DSG, the same logical schedule could have produced the cyclic
version under different real-time interleaving. The acyclic verdict
is fragile; a family-aware oracle surfaces that fragility.

**Q3. What probe would resolve the ambiguity?** One extra read (T3
of key 1, or T1 of key 0) collapses the family to one assignment.
A family-aware oracle can *propose* such probes; a single-DSG one
cannot, because it doesn't know there's a family.

Same shape as Aphyr's bugbash example: a query for "all even objects"
returns `{}` — was x unborn, or x = 1, or x = 3? Each yields a
different DSG. Cycle detection over the family is the operationally
useful, open question.

## Strongest version of H11 supported

E13's encoding implicitly represents the family-of-DSGs for
predicate-bearing observations: missing rows expand to disjunctions
over invisible-version explanations. We exhibited a 3-tx history
where two such explanations yield DSGs differing in cycle structure
(cyclic vs acyclic at SER), and confirmed by forcing each assignment
that E13 produces the correct per-DSG verdict on each.

## What this does *not* support

- **One example, not a class.** Many predicate-bearing histories have
  trivial families. Characterising which have cycle-distinguishing
  families is open.
- **E13 doesn't expose the family.** It is implicit. Surfacing
  forced/free versions and per-level family-acceptance as a
  first-class output is H12.
- **Not shown intractable for Elle.** `closed-predicate` reasons over
  invisible versions in its restricted language; we didn't run it on
  `pr(v<100)`. Plausible advance is over open-universe predicates
  (where `closed-predicate` returns `unsupported`).
- **Not algorithmically novel.** A graph algorithm enumerating
  assignments and running Tarjan would produce the same family-
  acceptance answer. SMT framing is convenient, not paradigm-shifting.

## Files

- `scripts/h11_family_demo.py` — runs the three cases.
- E13 disjunctions: `src/jepsen_smt/inference.py:551-592`
  (`check_si`) and `:861-893` (`check_ser`).
