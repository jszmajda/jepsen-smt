# SMT-Guided Fuzzing for Transactional Isolation: Local POC Brief

## Context

Jepsen-style testing of transactional databases typically uses undirected
random generation: produce histories of read/write operations, observe
what the system returns, check the resulting history against a consistency
model (Elle, Knossos). Coverage of interesting regions of history-space
is left to chance. Campaigns can spend the majority of their compute
in boring middle-of-the-space histories that are trivially legal under
any plausible isolation level.

The question this POC explores: can we use an SMT solver (Z3) to
*generate* histories that sit close to the boundary of what the claimed
isolation level permits, so that a buggy implementation is more likely
to produce an illegal observation? That is: front-load the solver with
the system’s claimed semantics, use the transactions’ own predicates to
prune the solution space, and emit edge-proximate candidate histories
as directed fuzz inputs.

## Thesis

SMT-guided input generation, combined with an existing isolation-checker
as the oracle, should find known anomalies faster than undirected random
generation on the same SUT, for well-formalized isolation levels.

Specifically: SQLite claims SERIALIZABLE isolation under its default
configuration and a weaker model under WAL with certain pragmas.
SQLite is extremely well-tested and unlikely to have real isolation
bugs, which makes it a good *negative control* for the POC: we should
see the generator produce edge-proximate candidates, and we should
see the SUT refuse to produce anomalies. If we want to see positive
hits, we can either inject a deliberately buggy proxy layer in front
of SQLite (e.g. a read-uncommitted fast-path that bypasses the engine
for some queries) or port the same harness to a database known to
have weaker-than-advertised isolation (e.g. older MySQL REPEATABLE
READ, which permits write skew).

## Scope

This is a weekend-scale proof of concept. Goals, in order:

1. Demonstrate the SMT encoding of a single isolation level
   (snapshot isolation) is tractable: Z3 can, given a transaction
   graph skeleton, produce schedules that witness a target anomaly
   (Long Fork or G2-item) in reasonable time.
1. Demonstrate the generator can emit *edge-proximate* schedules –
   ones that are one predicate-flip away from the anomaly – as
   fuzz inputs, not just anomaly witnesses.
1. Run those schedules against SQLite under a mode that *should* be
   vulnerable (configure it to provide snapshot isolation, not serializable,
   if possible; otherwise use a deliberately weakened proxy) and show
   the existing Elle checker correctly classifies the outputs.
1. Compare: over N minutes of compute, how many anomalies does
   SMT-guided generation find vs. undirected random generation
   with the same operation alphabet?

Out of scope for POC: distributed SUTs, network fault injection,
multi-region reasoning, shrinking, any serious performance work.

## Architecture

Four components, loosely coupled.

### 1. Model encoder

A Z3 encoding of a single isolation level. Start with snapshot
isolation because (a) it’s crisply formalized, (b) it has well-known
anomalies at its boundary (Long Fork, write skew, read skew), and
(c) Adya’s formalism (PL-2+) gives a direct translation into
constraints over operation dependency graphs.

Encoding sketch:

- Variables: per-operation commit timestamp, per-operation start
  timestamp, read-from relation between reads and writes.
- Constraints: SI’s rules (reads see a snapshot as of transaction
  start; no write-write conflicts between concurrent transactions).
- Anomaly predicates: encoded as *additional* constraints that, if
  satisfied, mean the history exhibits that anomaly.

The library `z3-solver` in Python is the path of least resistance.
Adya’s thesis and Cerone/Bernardi/Gotsman’s atomic visibility paper
are the reference texts for getting the encoding right.

### 2. Transaction skeleton generator

Produces *skeletons* – abstract transaction structures with
unbound values – to feed to Z3. A skeleton is a small DAG of
transactions, each containing reads and writes against a small
shared key space (say, 5-10 keys), with the predicates (WHERE
clauses) left as symbolic variables that Z3 will fill in.

This is where swarm testing enters: each campaign run picks a
random subset of skeleton features (e.g. “this run uses only
read-modify-write transactions and no pure reads”) to avoid
uniformly averaging out the interesting corners.

### 3. SMT-guided candidate synthesizer

The core novel piece. Given a skeleton and the SI encoding,
ask Z3 one of two queries:

- **Witness mode**: “Fill in the predicates and schedule such
  that the resulting history exhibits Long Fork.” This produces
  anomaly witnesses directly. Useful for validating the encoding
  and for oracle testing.
- **Edge mode**: “Fill in the predicates and schedule such that
  the history is *legal* under SI, but flipping any single
  predicate value would make it exhibit Long Fork.” This is the
  directed-fuzzing query. The resulting histories are the ones
  where a buggy SUT is most likely to cross the line.

Edge mode is implemented as a MaxSMT or as a two-query pattern:
find a model satisfying legality plus proximity-to-anomaly, where
proximity is measured as Hamming distance in predicate values.

### 4. Harness and oracle

Takes a candidate history, executes it against SQLite (one
connection per transaction, explicit BEGIN/COMMIT, respecting
the schedule order Z3 produced), records the observed reads,
and hands the resulting history to Elle (or a minimal reimplementation
of SI-checking for the POC) for classification.

Output: per-run classification (legal / exhibits-anomaly-X /
ambiguous) plus timing and Z3 statistics.

## Key Risks

1. **Modeling granularity.** This is where Kyle’s earlier SMT
   attempt stalled. If the encoding is too fine-grained (e.g.
   modeling per-row MVCC versions explicitly), the solver space
   explodes. If it’s too coarse, anomaly predicates become
   inexpressible. Aim for the Adya-level abstraction: operations,
   transactions, and dependency edges, not storage-level detail.
1. **Specification drift.** SQLite’s actual isolation semantics
   under various pragma combinations are not perfectly documented.
   The POC will almost certainly surface cases where our model
   disagrees with SQLite’s real behavior; those need to be
   classified as model bugs vs. SUT bugs honestly. Plan to
   cross-check against PostgreSQL REPEATABLE READ as a second
   reference implementation; PG’s SI is well-studied.
1. **Trivial anomalies only.** If the generator only finds
   anomalies that any naive random generator would also find
   in the first 100 runs, the idea isn’t earning its keep. The
   comparison against undirected random is the make-or-break
   metric.
1. **Solver timeouts on edge mode.** Witness mode is likely
   fast; edge mode with proximity constraints may not be. Budget
   per-query timeouts aggressively (say, 5 seconds) and fall back
   to witness mode or random if edge mode times out.

## Concrete Deliverables

- `model.py`: Z3 encoding of SI + Long Fork predicate.
- `generator.py`: skeleton generator with swarm-style feature subsetting.
- `synthesize.py`: witness-mode and edge-mode query wrappers.
- `harness.py`: SQLite executor.
- `oracle.py`: minimal SI-anomaly checker over observed histories
  (doesn’t need to be full Elle; just Long Fork and write skew
  detection is sufficient).
- `compare.py`: runs SMT-guided vs. random generation for a fixed
  compute budget and reports anomaly-find rate.
- `README.md`: results summary with honest assessment of whether
  the thesis held.

## Success Criteria

**Minimal success**: The SMT encoding is correct (witness mode
produces histories that Elle / the oracle agrees are anomalous;
edge mode produces histories that are legal but close). The
harness runs end-to-end against SQLite. Comparison against random
is instrumented, even if the numbers are unflattering.

**Strong success**: SMT-guided generation finds anomalies (in a
deliberately weakened SUT) at measurably higher rate than
undirected random, with the gap large enough that a reasonable
person would care. The edge mode, specifically, outperforms
witness mode – meaning the directed-fuzzing framing is doing
real work, not just “Z3 found the bug directly.”

**Negative result is also success**: If SMT-guided generation
is not meaningfully faster than random, that’s a real finding
and tells us directed generation isn’t the bottleneck –
modeling or shrinking is. Worth knowing before anyone invests
further.

## Open Questions to Resolve During Build

- Does SQLite have a mode that provides SI but not serializable?
  (Probably not; likely need a shim or a switch to PostgreSQL
  for realistic positive tests. Check `PRAGMA read_uncommitted`
  behavior and the journal modes.)
- What’s the right proximity metric for edge mode? Hamming
  distance on predicate values is the obvious first cut; might
  need something graph-structural (edges away from a cycle in
  the dependency graph).
- Is there an existing Z3 encoding of Adya isolation levels in
  the literature we can steal rather than rebuilding? (Cerone
  et al. have formalizations; check whether any are machine-readable.)
- How does this compose with coverage-guided mutation once we
  have a seed corpus? Out of scope for POC but worth sketching
  mentally so the architecture doesn’t preclude it.

## References for Claude Code to Pull

- Adya, *Weak Consistency: A Generalized Theory and Optimistic
  Implementations for Distributed Transactions* (PhD thesis, 1999) –
  the canonical formalism for transaction isolation in terms of
  dependency graphs.
- Cerone, Bernardi, Gotsman, *A Framework for Transactional
  Consistency Models with Atomic Visibility* (CONCUR 2015) –
  more modern formalization, closer to something mechanically encodable.
- Kingsbury & Alvaro, *Elle: Inferring Isolation Anomalies from
  Experimental Observations* – the current state of the art in
  isolation-anomaly detection from histories; worth reading for
  how the oracle side is structured.
- Groce et al., *Swarm Testing* (2012) – for the feature-subsetting
  bit of the generator.