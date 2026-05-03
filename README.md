# Jepsen-SMT: a ghost story about databases

> "When a query asks for everything matching X and gets nothing back,
> the answer is not a fact. It is a story missing its middle."

## The puzzle

Imagine you ask a database: *"give me every row where the value is even."*

It answers: *"there are none."*

A reasonable person hears one thing. A careful person hears several.
Maybe there really aren't any even rows. Maybe an even row was about to
be inserted, but the writing transaction hasn't committed yet. Maybe an
even row existed a moment ago and was deleted. Maybe one exists *right
now*, in another transaction, and your transaction's view of the world
is deliberately hiding it from you because the database has decided
that's what consistent reading looks like.

All four worlds produce the same observation: zero rows. The observation
is *informationally incomplete*. There is a **family** of hidden states
that could each be the truth.

Kyle Kingsbury (Aphyr — the author of [Jepsen](https://jepsen.io/) and
its checker [Elle](https://github.com/jepsen-io/elle)) called this the
**ghost story** problem in his Bugbash 2026 "Paranormal Forms" talk.
Each invisible candidate is a ghost: a possible past you cannot see, but
that the database might secretly be living in. The brief he posed:
"this proliferation of graphs may be intractable, *unless we find a way
to prove exactly which invisible version was selected.*"

This repository is one attempt at that.

## What's in this repo, in one paragraph

A constraint-solving substrate (built on the Z3 SMT solver) that takes
an observed sequence of database transactions — including queries with
WHERE clauses that returned partial or empty result-sets — and emits
the **structured family of hidden states** that could each have produced
it. On top of that substrate, a **probe ranker** that proposes targeted
follow-up queries scored by how much each one would shrink the family.
On top of *that*, an end-to-end demo that fires those probes against a
real running PostgreSQL (and, separately, real SQLite) and watches the
family of consistent stories collapse to one.

It works, on a small workload, with caveats explained honestly below.

## A glossary you actually need

A handful of terms only — defined where used, never piled up.

- **Isolation level** — the rules a database promises about what
  concurrent transactions can see of each other. Roughly: weaker means
  faster but spookier; stronger means slower but more predictable.
  PostgreSQL's `REPEATABLE READ` and SQLite's `WAL` mode are both forms
  of *snapshot isolation* (SI), where each transaction sees a frozen
  picture of the database from the moment it began.
- **Adya / DSG** — Atul Adya's 1999 thesis introduced the framework
  Jepsen and Elle use to reason about isolation: every concurrent
  history can be drawn as a *Direct Serialization Graph* of "this
  transaction depended on that one" arrows. If the graph contains a
  cycle of the wrong shape, the history violated the promised
  isolation level.
- **Predicate read** — a query with a WHERE clause: "everyone over 30,"
  "every row where status='pending'." As opposed to a point read
  ("give me row 42").
- **Ghost** — a row that *might* exist in some scenario consistent with
  the predicate read's result, but that the read itself cannot confirm
  or deny.

Elle is brilliant at finding cycles in the dependency graph. But for
predicate-bearing observations, **the graph itself is under-determined**:
the missing rows could each be unborn, deleted, or hidden, and each
possibility produces a different graph. Aphyr's brief was about that
proliferation. This project's substrate is a way of holding all of those
candidate graphs at once, as a single object you can query, narrow, and
ultimately collapse.

---

## The story arc, in three chapters

### Chapter 1 — Build a sound oracle

The first phase built **E13**: an SMT-based isolation-inference oracle.
It takes an observation of database operations (with reads, writes,
inserts, deletes, predicate reads, commits, aborts) and asks Z3:
*"is there any timeline of transactions, consistent with the rules of
isolation level L, that would have produced exactly what we saw?"*
If yes for `strict-serializable`, that's the verdict. If no, weaken to
`serializable`, then `snapshot isolation`, then `read committed`, until
something fits — or nothing does, in which case the history is
diagnostically broken.

This was hardened by **13 sequential rounds of context-free hostile
review** (`docs/red-team/RED_TEAM_E13_ROUND1.md` through `ROUND13.md`), each of which
found a real bug in the encoder until R13 came back with no findings
that survived scrutiny. **47 hand-built boundary cases** in the corpus
(`scripts/e13_boundary_map.py`); two property tests at **10,000+
randomly-generated cases each** (`scripts/e13_lattice_property.py` for
monotonicity; `scripts/e13_relabel_differential.py` for
key-renaming invariance) — both clean. Comparison runs against real
PostgreSQL: E13's verdicts agree with Elle's `closed-predicate` checker
on every translatable case.

The original framing was that "set theory beats graph algorithms on
shared ground." That framing **did not survive review**. The
context-free critique `docs/reviews/CRITIQUE_E13.md` and the neutral assessment
`docs/reviews/REPORT_E13.md` both concluded: on histories that produce a single
graph, an SMT-SAT encoding and Elle's cycle-detection are
*informationally identical*. E13 is no faster, no more discriminating.

It is, however, **type-correct, sound on the corpus, and capable of
talking about partially-specified worlds in a way Elle's graph
representation flattens away**. That last property turned out to be the
one that mattered.

### Chapter 2 — Re-read the brief

The pivot is the most important moment in this project, and it came
from going back to the original conversation. The Aphyr framing was
never *"go faster than Elle."* It was: *can a constraint engine
help close the open sets — surface structure that cycle-detection
necessarily flattens?*

A re-read of `docs/plans/thesis.md` and Aphyr's brief, with that lens, made the
shift clear. The constraint substrate the project had already built
was — accidentally — exactly a symbolic representation of the
family-of-stories the brief named. The work was not to invent something
new. The work was to **expose**, as a first-class API, the structure
that was already implicit inside the SMT encoding.

`docs/plans/PLAN_E13_GUIDER.md` is the executable plan that came out of the pivot.
Three phases, on a deadline, with adversarial review built in.

### Chapter 3 — Build the family API and the loop

Three artifacts, in sequence:

1. **`src/jepsen_smt/ghost_family.py`** — a `GhostFamily` data type.
   Given an observation, it decomposes the missing-information into
   *forced positions* (every story consistent with the observation
   agrees on what was at this slot) and *free positions* (the stories
   genuinely disagree). Free positions are exactly the ghosts.
2. **`src/jepsen_smt/experiment_guider.py`** — a probe ranker. Given a
   family with non-empty free positions, it proposes follow-up queries
   and scores each by how much it would reduce the family's entropy
   if you ran it.
3. **`scripts/h14_aphyr_demo.py`** — the headline. A closed loop
   that talks to a real PostgreSQL: extract the family from an initial
   observation, propose probes, fire the top-ranked probe at PG, take
   PG's answer, fold it back in, re-extract the family, repeat until
   one story is left.

Plus three subsequent improvements that the discipline of the project
demanded:

- **H17/H18 soundness fixes.** Two further encoder gaps surfaced under
  Phase-1 red-team review (cross-transaction INSERT/DELETE ordering,
  pure-WRITE on insertable predicates). Both fixed before the demo was
  declared done. See `docs/red-team/RED_TEAM_H17_FIX.md`, `docs/red-team/RED_TEAM_H18_FIX.md`.
- **SQLite port.** Same substrate, same demo logic, swapped backend.
  Byte-identical narrowing numbers on SQLite WAL.
  See `docs/reviews/CROSS_DB_PORT.md` and `scripts/h14_sqlite_demo.py`.
- **A hostile critique of the demo itself.** `docs/reviews/CRITIQUE_H14_DEMO.md`
  is a context-free reviewer reading the demo as adversarially as
  possible. It lands a real point. The honest framing in this README
  reflects that critique; we did not bury it.

---

## The honest result

End-to-end on real PostgreSQL `REPEATABLE READ`, `scripts/h14_aphyr_demo.py`:

- Initial observation: 3 consistent stories, 1 ambiguous (free) position,
  Shannon entropy ~1.585 bits.
- One probe iteration: PG answers; family collapses to **1** story,
  entropy 0.000 bits. Loop terminates.
- A harder workload with 2 free positions: the loop iterates twice and
  resolves.
- The narrowing comes from a **real PostgreSQL read**, not a simulation —
  PG returns a literal value, the merge step folds it in, and a no-op
  mutation fails the regression test (so the merge is not vacuous).

`scripts/h14_sqlite_demo.py` runs the same workload against SQLite WAL
and produces identical numbers. Both systems implement snapshot
isolation, so this is a *soft* generalization rather than cross-paradigm
proof — but the substrate is unchanged between them.

**The strongest critique of the demo, taken seriously.**
`docs/reviews/CRITIQUE_H14_DEMO.md` (worth reading before you cite the headline
anywhere) makes the point that the merge mechanism in the loop is
*technically* a candidate-elimination check parameterized by PG's
observed value, not a Bayesian posterior update over a probability
distribution of hidden states. The loop *works* in the practical sense:
different PG answers produce genuinely different post-states; a no-op
mutation fails regression; the substrate generalizes. But the framing
should not overshoot what the code does. It is a real, working
narrowing loop on a real database. It is not a probabilistic-inference
framework. The README, like `FINDINGS.md`, says so plainly.

---

## Pointers — read these in roughly this order

| File | One line |
|---|---|
| **`FINDINGS.md`** | The central technical narrative. Start here if you want depth. |
| **`HYPOTHESES.md`** | Every claim H0–H18, with current defensibility status. |
| **`STATUS.md`** | A layman-readable journal of how the project evolved. Newest entries on top. |
| **`docs/plans/PLAN_E13_GUIDER.md`** | The three-phase plan that drove Chapter 3. |
| **`docs/reviews/REPORT_E13.md`** | Neutral clinical assessment of the Chapter-1 oracle. |
| **`docs/reviews/CRITIQUE_E13.md`** | Adversarial review that demoted the original "faster than Elle" framing. |
| **`docs/reviews/CRITIQUE_H14_DEMO.md`** | Adversarial review of the Chapter-3 demo. Read this to understand what the loop does *not* do. |
| **`docs/reviews/CROSS_DB_PORT.md`** | The SQLite WAL generalization datapoint. |
| **`docs/plans/thesis.md`** | The original POC brief. |
| **`docs/plans/PLAN.md`** | The 12-experiment portfolio that framed E1–E13. |
| **`docs/COLLABORATION.md`** | How the human/LLM collaboration actually ran. |

The headline code:

| File | What it is |
|---|---|
| `scripts/h14_aphyr_demo.py` | The end-to-end loop against PostgreSQL. |
| `scripts/h14_sqlite_demo.py` | Same loop, SQLite WAL backend. No PG required. |
| `scripts/e13_boundary_map.py` | The 58-case boundary corpus, runs in seconds. |
| `src/jepsen_smt/ghost_family.py` | The API that exposes the family of stories. |
| `src/jepsen_smt/experiment_guider.py` | The probe ranker. |
| `src/jepsen_smt/inference.py` | E13: the SMT encoding of isolation-level consistency. |
| `src/jepsen_smt/elle_bridge.py` | Translation layer to Jepsen's Elle for cross-checking. |

And the quality discipline:

**49 `RED_TEAM_*.md` files** in `docs/red-team/`. Each one is a
context-free hostile review of a specific claim or artifact, run by an
adversarial agent that did not see the work being defended. Every round
materially changed the picture — sometimes finding a real bug,
sometimes forcing an honest reframing. The project's central discipline.

---

## How to actually run something

```bash
# Install (macOS, arm64; see INSTALL_NOTES.md for details)
brew install python@3.14 postgresql@16 yices2
/opt/homebrew/opt/python@3.14/bin/python3.14 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -e .

# Smoke tests, in order of how much setup they need

# 1) The boundary corpus — pure Python + Z3, no DB, runs in seconds.
.venv/bin/python scripts/e13_boundary_map.py

# 2) The headline demo against SQLite WAL — no PG needed.
.venv/bin/python scripts/h14_sqlite_demo.py

# 3) The headline demo against real PostgreSQL REPEATABLE READ.
#    Requires a running local PG with a database and role you can write
#    to; see scripts/h14_aphyr_demo.py header for env vars.
.venv/bin/python scripts/h14_aphyr_demo.py
```

---

## What is *not* here, said plainly

So no one is misled by what they read above:

- **No PostgreSQL `READ COMMITTED` narrowing.** PG-RC has no snapshot
  semantics for the loop to propagate against. The narrowing demo runs
  on PG-RR (and SQLite WAL) only.
- **No MySQL or CockroachDB ports.** Both deferred — would need fresh
  brew installs and adapter work; nothing principled blocks them.
- **Not the literal `WHERE n % 2 = 0` from Aphyr's brief.** Our
  predicate vocabulary doesn't include `mod`; we use `range`. The
  *structure* of the result is the same. The *literal example* in the
  talk is not what the code runs.
- **No Bayesian posterior update.** The merge primitive is a
  candidate-elimination check parameterized by PG's observed value
  (see `docs/reviews/CRITIQUE_H14_DEMO.md`). It narrows. It is not a probabilistic
  inference framework over hidden states.
- **No formal soundness proof.** The encoder is sound on the corpus
  and on 10,000+ random cases per property test, with 13 rounds of
  red-team review behind it. That is not the same as a proof.

---

## Why this might still matter

Aphyr's brief named a specific thing — that the family of consistent
graphs behind a predicate-bearing observation is structure, not noise,
and that exposing it as structure is the missing piece. This project
built one substrate that does exactly that, demonstrated it narrowing
on a real database, ported it to a second database, and submitted every
strong claim to a hostile reviewer who didn't see the original work.

What's here is a foundation, not a finished framework. The honest read
is in `FINDINGS.md` and `docs/reviews/CRITIQUE_H14_DEMO.md` together: the loop is
real, the substrate generalizes within the SI family, and there is
useful work left to do — most of which is named in `HYPOTHESES.md`.

If you want the technical story, read `FINDINGS.md` next. If you want
to watch the loop fire, run `scripts/h14_sqlite_demo.py`.

---

## License

Eclipse Public License 2.0 — same family as Jepsen and Elle. See `LICENSE`.
