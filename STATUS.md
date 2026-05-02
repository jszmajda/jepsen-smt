# Project Status & Learnings

## In one paragraph
This is a finished research project about a particular kind of database test. Databases promise that when many users hit them at once, certain rules will hold — for example, nobody sees half-finished work. When a query asks "give me everything matching this condition" and gets nothing back, the answer is *informationally incomplete*: many different secret stories about what was actually inside the database would all produce the same blank result. Each story implies a different set of relationships between the transactions. This project asked whether a *constraint-solving engine* (a logic puzzle solver that can reason about whole *families* of possible answers at once) can describe that whole set of secret stories, then propose targeted follow-up workloads — extra queries to run — that would distinguish which story is the real one. Against a real PostgreSQL database, end-to-end: yes. The test harness becomes an *experiment-guider* — it doesn't just judge a recorded run, it actively asks the database the next sharpest question and folds the answer back in.

## Where the project ended up
The project closed in three phases. **Phase 1** hardened the engine that decides whether a recorded run is legal, fixing two soundness bugs in patterns the next phase needed (one in cross-transaction ordering with row creation and destruction, one where a basic three-step pattern — one transaction creates a row, another updates it, a third reads — was being silently rejected at every correctness level). **Phase 2** built the experiment-guider on top of that hardened engine, in three rounds. Round 1 built the structured "what's pinned down vs. what's still open" output. Round 2 built the part that scores follow-up workloads by how much they would shrink the family of consistent stories. Round 3 was the headline: an end-to-end demo where the engine starts from an ambiguous PostgreSQL observation, ranks possible probes, schedules the top one against the live database, and folds the answer back in. The first attempt at round 3 ran clean end-to-end but the family didn't actually narrow — diagnosed as a mismatch between the chosen database setting and the snapshot semantics the narrowing step assumed. The rework round picked a more disciplined database setting, treated the probe's read as retroactively part of the original ambiguous transaction, and demonstrated narrowing literally — three consistent stories collapsed to one in a single iteration on a real PostgreSQL observation. **Phase 3** rewrote the central findings document and closed the project journal.

## What the project showed, in plain terms
The original conference question was: can set-theoretic reasoning push past the standard tool's graph-cycle algorithms? The honest answer is that the question had a more useful reframing. Graph-cycle detection answers "is this observation consistent with correctness level X?" This project answers a different question: "*how many* consistent stories admit this observation, *which positions* are pinned down vs. open, and *what query would maximally disambiguate them*?" The two are complementary. The project demonstrates the second question can be answered automatically against a real database, and that the answer it produces actually narrows the family.

## What's coming next (out of project scope)
- An externalized benchmark in the style of the standard public reference set.
- More vocabulary in the predicate language ("modulo," "matches the pattern," and so on) to support the literal example in the original conference brief.
- Snapshot-aligned scheduling generalized beyond the demo's hand-coded case.
- Performance comparison at larger scale, where the constant-factor crossover with the standard tool would become measurable.

## Experiments

A plain-English catalog. Each entry: what the experiment asks, what
we learned, and where it stands now.

### E1 — Smart vs. random workload generation (strong)
Compare workloads designed by a logic-puzzle solver against random
workloads on the same database. The smart method finds the bug every
time; a fair-random opponent finds it about a fifth of the time. A
five-times advantage, above our pre-set bar of two. The original
flashy "twenty-times" headline shrank under red-team review (random
was unfairly weak), and we discovered the solver wasn't actually
steering — the test shape was hand-written. We rebuilt the generator
so the solver actually invents the test shape; the win held up.

### E2 — Comparing logic-puzzle engines (strong)
Three different engines (Z3, cvc5, Yices) get the same test problem;
do they pick the same answer? Across twenty problems they disagree
about half the time. The interesting nuance: Z3 is the odd one out;
cvc5 and Yices always agree with each other. A revival story — an
early scout had wrongly killed this experiment, then a red-team
review of that scout pulled it back into play.

### E3 — Mutation-loop search (re-opened)
Take a workload near the bug-boundary and tweak it incrementally to
find more bugs nearby. Originally killed by a probe at a 1.93 ratio,
just under the 2.0 bar. A red-team review found the kill was a
small-sample artifact — bigger samples give five-times, natural
tweaks give forty-times. Back on the active list pending a re-run
of the probe with a more careful sample size.

### E4 — Stochastic search over workloads (re-opened)
A random walk that probabilistically prefers buggier-looking
workloads. Shares E3's assumption about local structure in workload
space. Killed and restored alongside E3 by the same red-team finding.
Pending the same probe re-run.

### E5 — Targeted bug-class generation (strong)
Can we aim the smart method at one specific kind of bug rather than
bugs in general? When we asked for type A we got type A 100% of the
time and type B 0% of the time, and vice-versa. Targeting works as
designed; this also has a pending red-team review.

### E6 — Concurrency-width and bug rate (tentative kill)
Hypothesis: workloads with more transactions running concurrently
should expose more bugs. The probe found a correlation just under
the 0.3 bar. Likely a saturation issue — workloads with conflicts
always show bugs and workloads without never do, regardless of
width. Red-team review pending; if it follows the pattern of the
last two reviews, the kill could overturn.

### E7 — Manifold learning (post-POC)
Research-direction idea: train a classifier to learn the boundary
between legal and buggy workloads. Out of weekend scope; needs a
labeled corpus that depends on Tier-1 results. Stubbed.

### E8 — Pruning-knowledge base (weak)
Maintain a list of workload shapes that *provably* can't expose any
bug, and skip them. Framework is sound (zero false positives in
cross-validation) but the prune rate is only one in seven, below our
one-in-four bar. Adding more class definitions would raise it; at
the current single-class scale the payoff is real but small.

### E9 — Counting bug-bearing workloads (strong)
Theoretical question, no database needed: for one small fixed
workload shape, how many distinct legal histories exist and how
many contain the bug? Answer: 130 legal histories total, 60 of
which contain write skew. That's a theoretical ceiling — the best
score any sampling method could achieve on that shape — and a
useful sanity check for the other experiments.

### E10 — Independent-checker cross-validation (post-POC)
When our judge classifies a workload as buggy, ship the verdict to
a totally independent checker (Elle) and see if they agree. Tooling-
blocked — needs a Clojure environment we don't currently have. Out
of weekend scope; stubbed.

### E11 — Head-to-head database matchup (strong, with caveats)
Run the same workloads against three databases (clean baseline,
loose mode, strict mode) and verify they show the textbook pattern.
Twenty-three of twenty-three matched. The red-team review weakened
the framing — SQLite's "perfect score" was its writer-lock blocking
the second transaction from running, not its isolation guarantee.
We patched the judge to label that case honestly. The headline
survives, with sharper labels and an explicit no-op-database
control to detect future blind spots.

### E12 — Multi-clock theories (post-POC)
Research direction: distributed-database isolation depends on clock
semantics, and an SMT encoding of those clocks could expose bugs in
distributed systems. Thesis-chapter scale; needs cluster tooling
we don't have. Stubbed.

### E13 — Set-theoretic inference oracle (converged, thirteen-round red-team complete)
The experiment the whole project was originally about. Can a
constraint-solving approach push isolation inference past the
standard tool's graph-cycle algorithms? Yes — and now with the
strongest backing the project can offer. E13 handles row
creation and destruction (INSERT and DELETE) as first-class
operations alongside writes-to-existing-keys and reads. The
hand-built boundary corpus stands at forty-seven cases, all
classified textbook-correct. A 120-case generated corpus runs
through PostgreSQL in two modes with only the documented
value-phantom disagreement remaining. Two property tests run
clean over twenty thousand random cases each. Thirteen rounds
of red-team review now in the books — twelve found a bug, the
thirteenth found nothing and confirmed convergence. Three
documented disagreements with the standard tool remain, all
defensible.

### Probe P1 — Hand-encoded validation (passed)
Tiny gate before E1: does the encoded workload, when run end-to-end,
produce the predicted outcome on each database? All three predictions
matched. Greenlit E1.

### Probe P2 — Engine portfolio (overturned kill)
Do three different solvers return the same answer on a test problem?
Originally said yes (which would have killed E2). The red-team review
found a real bug in our test code (one engine silently dropped a
constraint) plus the test problem was too narrow. Kill overturned;
E2 then ran with a strong result.

### Probe P3 — Workload-locality clustering (overturned kill)
Are workloads near the bug-boundary clustered together? Originally
barely (1.93×, just under 2.0 bar). Red-team review found the kill
was small-sample/seed-specific; bigger samples gave five-times,
natural tweaks gave forty-times. Overturn pulled E3 and E4 back
into play.

### Probe P4 — Concurrency-width correlation (pending-review)
Does running more transactions at once expose more bugs? Said no
(correlation 0.286 below 0.3 bar). Red-team review currently
running.

### Probe P5 — Pruning class size (passed)
What fraction of random workloads are obviously bug-free? About one
in twelve, with a near-instant classifier and zero false positives
under verification. Greenlit E8.

### Probe P7 — Concurrent observability (passed)
Can we measure the three databases differently on the same workloads?
Yes — every workload produced measurable read-sets and the databases
diverged on a meaningful fraction. Greenlit E11.

## What we've learned (journal)

### 2026-05-02 — Phase 3: project closes — narrowing demonstrated end-to-end against real PostgreSQL
The Phase 2 round-3 rework landed and the headline holds literally. The reviewer of the rework verified live: an ambiguous PostgreSQL observation initially admits three consistent hidden-state stories with one open position; a single iteration of the experiment-guider — pick the highest-scoring probe, schedule it against the database in the right snapshot window, fold the answer back — collapses the family to one consistent story with zero open positions. A separately-built harder case (two open positions, twelve initial stories) iterated through two rounds to converge on two stories. Phase 3 rewrote the central findings document to tell the three-chapter arc honestly — the substrate fixes, the experiment-guider build, the live demonstration — and this entry closes the project at its terminal state.

### 2026-05-02 — Phase 2 round 3: end-to-end demo runs, but the family doesn't narrow
Round 3 of the experiment-guider build (see Glossary) just landed, and the result is mixed in an instructive way. Every piece of the loop wired up correctly: the engine described the *family of consistent stories* (see Glossary) for an ambiguous PostgreSQL observation, the probe ranker scored candidate follow-up workloads by *information gain* (see Glossary), the top-ranked probe was scheduled against the real database with snapshot-aligned timing, the database returned the expected answer, and the result was folded back. Plumbing: clean. But the family did not shrink. The diagnosis is mechanical, not strategic — the engine's family-describer treats the follow-up probe as a brand-new transaction with its own independent snapshot point, so what the probe sees says nothing about what the *original* transaction's snapshot must have contained. The gap is in how the engine connects probe evidence to original-transaction snapshots, not in the guider, the ranker, or the harness. Two unblocks are on the table: treat the probe as retroactively part of the original transaction's snapshot (engine work), or build a different ambiguous setup where the probe's independent snapshot is genuinely informative (no engine work). A red-team reviewer is now attacking this finding to verify the diagnosis and check whether either unblock can demonstrate live narrowing. If the reviewer confirms the diagnosis and at least one unblock works, a focused rework round will deliver the headline narrowing claim; otherwise, Phase 2 closes with "plumbing works, narrowing is gated on engine integration" and Phase 3 begins.

### 2026-05-02 — Phase 2 rounds 1 and 2 ship, each catches material problems on review, each reworks clean
Two rounds of the experiment-guider build landed on the same day, and the discipline did its work both times. **Round 1** built the structured "what's pinned down vs. what's still open" output: *forced* positions where every consistent story agrees, *free* positions where the stories disagree, all decomposed by correctness level. The reviewer caught two real problems in the first attempt — the trick the engine used to characterize ambiguity (a synthetic read prepended to the schedule) was leaking the reading transaction's own writes into the answer, and the per-level free-positions labeling was lumping candidates that only fit at the loosest level together with candidates that fit strict levels. The rework moved the prepending point so own-writes can't leak, and replaced the flat list with a per-level dictionary so callers can see exactly which level admits which candidate. **Round 2** built the *probe ranker* (see Glossary): three probe types — direct read of one ambiguous position, a partitioning predicate that splits the candidate set, an injected real-time ordering edge — each scored by Shannon-style information gain. Reviewer caught a calibration bug (the original ranker called itself a "conservative under-promise" but actually overshoots when ambiguous positions are correlated AND when the probe sits after all original transactions) and a plumbing bug (the schedule the ranker emitted would crash the database driver). The rework added a helper that attaches the probe to the original schedule cleanly, replaced the over-confident "lower bound" framing with honest "best-effort estimate", and reframed when the schedule needs the probe to fire *during* an ambiguous transaction's snapshot window rather than after.

### 2026-05-02 — Phase 1 closes: four teams, one extra round, the engine is trustworthy
Phase 1 (substrate hardening) is now closed. Three of the four teams ran one round-4 cycle each and shut clean; team B — working on the most fundamental soundness fix — needed a fifth round and got it. **Team A** narrowed its earlier insert/delete ordering fix to fire only at the *strict-real-time* level, not the looser serializable level — the prior version was over-tight on histories where two transactions pass each other in unobserved ways. A fourth filter, gating on "did anyone actually observe the inserted row downstream," closed it. **Team B's first H18 fix was overturned by its own reviewer** for three reasons: a false claim about test results (the test was reported passing when it had actually failed seven times), a fresh regression at the loosest consistency level introduced by widening one helper but not its parallel sibling, and a separate widened gap on transactions reading values they had written themselves. Round 5 closed all three: the test was literally re-verified (now 30,000+ cases across many random seeds, all clean), the missing helper was added for the loosest level, and a new helper was added that catches the *self-write read-back* (see Glossary) case for transactions starting with no inserted row. The honesty bar was high — round 4 caught a false claim about exactly the test round 5 was supposed to fix. **Team C** closed at round 3 with no round 4 needed. **Team D** closed four minor framing issues from round 3; one open backlog item — its docstring-vs-code lint has a regex-coupling weakness that watches one specific Clojure dispatch idiom but not two others used elsewhere in the same file, so a future refactor could innocently bypass it. Net: the H18 fix composes correctly with the earlier PG-UPDATE-no-op and insert/delete-ordering fixes; 58 hand-built boundary cases match the textbook answer; 30,000+ random brute-force cases match. Phase 1 GATE: GREEN. A small process finding worth recording: the project's Python virtual environment was set up to point at one specific worktree, which produced false test failures in other worktrees; reinstalled to point at the main repo after the merge. Phase 2 begins now — a fifth team (E) builds the actual experiment-guider on top of the now-trustworthy engine, with three rounds of its own (forced/free output → probe ranker → end-to-end PostgreSQL demo), each with its own red-team review.

### 2026-05-02 — Three rounds of attack-and-mend, one real soundness bug surfaces, and the build plan splits into phases
Each of the four teams has now run three rounds of expansion-and-review, and the pattern from earlier rings of the project keeps holding: every initial claim had something wrong with it, every second round fixed the obvious things, every third round either closed the issue or surfaced a smaller one. The biggest catch came from the team counting how many *hidden-state stories* (see Glossary) survive at each correctness level — its reviewer turned up a real soundness bug in a piece of the verdict-passer that any normal application would trip over. The pattern is the textbook one: one transaction creates a new row, a second transaction updates it, a third reads the new value — and the existing engine was silently rejecting that as if the row didn't exist, across all four correctness levels. Recorded as Hypothesis 18, it became the load-bearing item to close before the *experiment-guider* (see Glossary) build can start. The work is now organized into three phases: harden the substrate (Phase 1, in flight), build the guider on top (Phase 2, dispatched and waiting), wrap up (Phase 3). Team B's first attempt at the H18 fix was overturned by its own reviewer for introducing a fresh regression at the loosest level and widening a separate self-write gap; team B is now in round five working those three concrete findings, and once it lands Phase 1 wraps.

### 2026-05-02 — Two outside reviews, one uncomfortable finding, and a pivot
Two independent re-reads of the project — one hostile, one clinical — agreed: what we built is a faithful re-implementation of the same yes/no question the field-standard tool already answers. The thirteen rounds of bug-fixing made our verdict-passer honest about its own design intent (which is real work), but they didn't deliver the genuinely new capability the headline implied. Then a conference brief from the standard tool's author named the gap precisely: when a query asks "give me everything matching X" and gets nothing back, many *hidden-state stories* (see Glossary) fit that observation, and the existing tools can only reason about one story at a time. Our constraint-solver, almost by accident, is the right shape to represent the whole *family of consistent stories* (see Glossary) at once — we just never asked the set-shaped questions. So the project pivots from "is this history legal?" to "what are all the consistent stories, and what must be true across every one of them?" Today four teams launched in parallel — clearest demonstration of the new framing, counting how many stories survive at each correctness level, symbolic operations on the version-sets predicates pick out, and an audit of the bridge to the standard tool — each with an experimenter currently running.

### 2026-04-29 — Thirteen rounds of attack, twelve bugs caught, the verdict-passer converges
The user said: keep attacking E13 until you can't find anything new. Thirteen sequential red-team passes followed, each a fresh attacker given the prior round's claims and told to break them. Twelve rounds caught a real bug — some were database-behavior gaps (the most important: PostgreSQL's UPDATE quietly does nothing when the row isn't there, and a transaction that writes the same key twice only commits the last value), some were soundness holes that a hostile observation could exploit, and one was an internal sentinel value colliding with a legitimate user value (fixed by switching to a string sentinel). Round eleven made a structural fix that consolidated several late-round bugs into one root cause: the verdict-passer was iterating only over keys in a declared range, missing keys outside it. Two automated *property tests* (see Glossary) were added — one asserts stricter models always reject what looser models reject, one asserts that renaming an out-of-range key shouldn't change the verdict — and both pass over twenty thousand random cases. Round thirteen found nothing new; convergence confirmed. Three documented disagreements with the standard tool remain, all defensible: value-versus-membership phantom under match-everything, a stricter "lost row" rule, and an intra-transaction write-after-delete case where E13 follows real PostgreSQL semantics rather than the abstract textbook rule.

### 2026-04-27 — INSERT/DELETE land, two red-teams move the picture, the corpus grows to nineteen
Three new capabilities went into our verdict-passer this week. First, row creation and destruction (INSERT and DELETE) now flow through the engine end-to-end, matching the full vocabulary of the field-standard predicate-aware checker. Second, a schedule-driven driver runs carefully-ordered transactions against a live PostgreSQL — used to confirm that strict mode prevents the textbook phantom and loose mode allows it, exactly as predicted. Third, a 30-case generated phantom corpus runs through both isolation modes; building it shook out two real bugs in the harness.

Then the discipline did its work. A red-team review of the new driver found that a malformed schedule (one stray operation after a transaction's commit event) silently overwrites observations and can manufacture fake bugs. The empirical phantom-vs-no-phantom split held, but the harness should reject malformed schedules — flagged, not yet fixed. A second review *overturned* the claim that INSERT was handled correctly: a piece of writer-search code, inlined in two places, knew about ordinary writes but not INSERTs, so a workload where one transaction inserts a row and another reads it was being silently downgraded to a weaker correctness verdict than the database actually delivered. Four related issues came along too: a similar gap on concurrent-INSERT conflict detection, two paths where an internal deletion sentinel could leak into observations and mask real anomalies, and a bridge-side bug pre-populating to-be-INSERTed keys as already existing — a genuine source of disagreement with the predicate-aware checker we'd been blaming on definitional differences.

Today we applied all five recommendations, added seven new boundary cases that explicitly exercise INSERT and DELETE, and red-teamed the patch. The corpus is now nineteen cases, all classified textbook-correct by our engine. The predicate-aware checker now agrees on every supported case except the previously-documented match-everything phantom. The new red-team supported all five fixes as load-bearing, with one weakening: the corpus's display code was bucketing strict-serializable and merely-serializable into one label, so a regression inside the strict-serializable check would have slipped past — patched in the same commit.

Twelve red-team reviews now in the books; every one materially changed the picture. Two open follow-ups: the malformed-schedule defense in the driver, and a pre-existing "lost row" pseudo-anomaly gap (the verdict-passers silently accept transactions that read nothing where they should have seen something).

### 2026-04-26 — Boundary mapped: twelve for twelve, one principled disagreement
Instead of more workloads off the same template, we built a *boundary corpus*: twelve hand-picked scenarios with textbook-correct verdicts, mapping where the three referees agree and pull apart. Coverage spans row-leaves phantoms, value-change phantoms, predicates outside the field-standard tool's restricted dialect, self-read writes, and match-everything predicates.

Our engine: twelve for twelve. The default cycle-hunter: seven, mostly by defaulting permissively when blind to predicates. The predicate-aware checker handled eight (four outside its language) and got seven right.

The lone disagreement is crisp. A row's value changes under a "match everything" predicate, split two ways. In one, the same transaction asks twice and sees two answers. In the other, three transactions cooperate to produce it. All three referees handle the cross-transaction case; only our engine catches the within-transaction case. The predicate-aware checker defines "phantom" by membership — a row enters or leaves. Ours defines it by value — any difference in returned rows. The textbook formalism the central question rests on aligns with value-based.

Side finding: roughly 280 times faster per case once startup is amortized; twelve small histories isn't a benchmark.

Eleven red-team reviews are in the books, every one materially changing the picture. A consolidated write-up now exists.

### 2026-04-26 — The fair head-to-head, and the verdicts agree
Yesterday's biggest red-team finding was that the field-standard tool ships a *separate* predicate-aware checker we'd been ignoring. Today we wired it up. Every recorded workload now passes through three referees: our engine, the standard tool's default checker, and the standard tool's predicate-aware checker.

A small translator handles the language gap. Our predicates are flexible ("equals N," "not equal," "greater than," "match everything"); the predicate-aware referee accepts only a subset. The bridge translates what it can and flags the rest as untranslatable, after which that referee returns "not supported."

The headline is the canonical phantom: a transaction asks "give me everything where value equals one hundred," someone inserts a matching row, the transaction asks again and gets a bigger set. Three verdicts. Our engine: only the loosest model. Default cycle-hunter: strictest possible — without predicate vision it sees no conflict. Wrong answer. Predicate-aware referee: read-committed only, with a specific cycle flagged. Our engine and the predicate-aware referee land in the *same place* on the *same evidence*. The fairness test cleared.

On predicates outside the supported subset — we tried "not equal to a hundred" — only our engine returns a verdict; the predicate-aware referee correctly abstains. The real differentiator territory.

One disagreement is queued. On the trivial "match everything" predicate, our engine flags a phantom while the predicate-aware referee passes. Either we're over-strict or it misses this shape.

A small bug fell out: the first cut identified predicate reads by list-lookup, and two structurally-identical reads collided onto the same hit. Fixed by tracking original position.

Yesterday's honest claim — "for arbitrary predicates we're the only oracle; for the restricted subset, both work" — is now demonstrated rather than asserted.

### 2026-04-26 — Predicate reads land, three agents attack in parallel, ten-for-ten on the red-team scoreboard
Big batch today. The capability the central thesis was always supposed to lean on — *predicate reads*, queries that ask "give me all rows matching this condition" rather than "give me the row at this exact key" — went in end-to-end. Data model, database harness, textbook-rule judge, constraint-solving engine, all the way through. We synthesized a textbook *phantom read*: one transaction asks the same question twice in a row and gets two different sets of rows back, because someone else slipped a new matching row in between. The engine classified it correctly as evidence of the loose model. That's exactly what the textbook says should happen, and it's the case the underlying theory was specifically about.

Then we did the discipline: three independent red-team agents, all attacking simultaneously, each from a different angle. One attacked the new logic and the constraint encoding. One attacked the plumbing — the harness, the judge, the data flow. One attacked the comparison claim against the standard tool. All three came back with substantive findings.

The first agent caught a real correctness bug. A trivial single-transaction workload — write a key, then ask a predicate question that includes it — was being misclassified at the loose model when it should have been at the strictest. The cause: predicate queries weren't honoring the rule that a transaction sees its own pending writes. The point-key code already had this short-circuit; the predicate code didn't. Fixed by adding the same logic.

The second agent caught two more real bugs. The first was a security hole: the piece of code that turns a predicate question into a database query was building the query by string-glueing, which means a maliciously-shaped predicate value could smuggle in arbitrary database commands. The agent demonstrated this empirically — a predicate value crafted to inject extra clauses produced a fabricated row in the result set. Fixed by validating predicate values as plain integers before building the query. The second bug: the phantom-detector was comparing predicates by raw structural equality, so two predicates that ask the same question but happen to be written differently were treated as different questions. Fixed by canonicalizing predicates before comparing them.

The third agent's finding was the most important for the project's pitch. We had been claiming predicate reads are a "structural differentiator" from the standard cycle-hunting tool. That's mostly true — the standard tool's default checker has zero predicate support — but the same project ships a *separate*, fully-implemented checker specifically for a restricted predicate language under a closed-world assumption (only certain question shapes, only over a known finite set of values). The bridge wasn't wiring that one up. So the honest restated claim: for arbitrary predicate workloads in an open world, our engine is the only oracle; for the restricted subset the other checker covers, both work, and we owe a fair head-to-head. Less swaggering than yesterday's framing; more defensible.

Score: ten red-team reviews completed across the project, every one materially changing the picture. Ten for ten. The pattern is striking. Tomorrow's work is the head-to-head against the restricted predicate-checker — the harder fair test of the central thesis.

### 2026-04-26 — The central claim survives a thorough red-team, smaller and more honest
The seventh red-team review landed, on yesterday's "twenty-seven of thirty" headline — the most consequential result the project has produced. As predicted, it materially changed the picture. Seven for seven now.

Three weakenings came back. First, bookkeeping: of the thirty workloads in the corpus, only twenty-three were genuinely distinct. Seven were duplicates produced by the workload generator under a fixed random-seed setting, so "thirty independent data points" was inflated by about a third. Second, a configuration-knob sensitivity. The standard tool's three-out-of-thirty agreement turned out to hinge on a single boolean option; flip it the other way and the standard tool returns "strictest model" on all thirty, with zero agreement. The split was contingent on one switch.

The third finding was the load-bearing one. Our *bridge* — the harness piece that translates our recorded observations into the form the standard tool consumes — was quietly throwing away per-transaction real-time information that our own engine was using. The bridge projected every workload as if all transactions began first and all committed afterward, giving the standard tool a flattened view of which transactions actually overlapped in real time. So our engine wasn't just inferring more cleverly; it was working from richer evidence the bridge had denied the standard tool. The "graph algorithms can't reach this conclusion" framing was misattributing a harness-pipeline asymmetry to a fundamental algorithmic gap.

What survives is solid. We brute-forced every possible one-transaction-at-a-time ordering on every workload in the corpus and confirmed none admit a valid serial reading. So when our engine says "no valid serial ordering exists," that statement is sound. The mathematical core is intact. What this corpus doesn't establish on its own is the stronger phrasing about what the standard tool structurally can or can't do.

We acted on the load-bearing finding. The bridge now passes per-transaction real-time evidence through intact. The corpus deduplicated to genuine distinct workloads. We re-measured. The honest restated headline: on thirty truly-distinct workloads, given identical evidence to both classifiers, our engine detects twenty-four ordering-conflict cases the standard tool misses; the standard tool agrees with our engine on six (up from three). The harness asymmetry accounted for about three of the originally-claimed disagreements; the remaining twenty-four are real inference-power differences that survive a fair fight. Smaller than yesterday, but defensible against the actual attack — which is the point of running the reviews.

Today tested one angle. Others remain — different configuration options, more diverse workload skeletons, larger samples. The pattern of the last seven reviews suggests at least one of those will move the picture again. Predicate reads, the genuinely-novel capability versus the standard tool, also remain unbuilt; that's likely where the cleaner story lives.

### 2026-04-26 — The central claim gets its first real number, and the red-team scoreboard is striking
The central thesis got a number against a real corpus today. Thirty small workloads shaped to expose write skew, run through PostgreSQL in its loose setting, classified by two referees — the field-standard cycle-hunting checker, and our new constraint-solving engine.

Our engine classified all thirty at the looser, write-skew-permitting model. The standard tool classified twenty-seven of thirty at the *strictest* model — the inference-power gap we predicted. It needs to reconstruct a per-key ordering of writes; on these short records it couldn't, and defaults permissively. Hand-walking the canonical case shows no valid one-at-a-time ordering exists for those transactions; our engine catches that directly.

A small bug fell out alongside: the engine had been ignoring that a transaction sees its own pending writes, looking only at *committed* writers. Patched.

Second piece: the red-team scoreboard. Of six reviews completed across the project, *every single one* has materially changed the picture — three reversed kill verdicts outright, one partly reversed a flashy headline, one weakened a positive verdict, one revealed an outright bug. Six for six. Of seven outstanding reviews, the most consequential is on today's corpus result, running now; the pattern says it will find at least one weakening, and we'll restate then.

### 2026-04-26 — The central experiment is running, and agrees with the standard tool on five of six textbook examples
The headline question got a first data point. Three pieces went in.

A *bridge* to the field's standard bug-finding tool. Apple's bundled Java was missing pieces the tool needs; a different Java plus a fast-starting bundle did it. Smoke-test on canonical write-skew: classified correctly.

A *ground-truth capture*: synthesize plausible observations from our six textbook examples and record the standard tool's verdict. Two match end-to-end. The other four reveal a subtle point: most textbook bugs are "this loose setting permits, this stricter setting forbids." Synthesizing under the stricter setting leaves a clean record, so the tool returns the strictest possible verdict, not the textbook's intended one. Not a flaw; a property of the inference problem, addressed later with richer observations.

The *inference engine*: given a record, it asks a logic puzzle solver whether a coherent assignment exists — when each transaction took its snapshot, when it committed — consistent with the observations under each candidate correctness model, and returns the strictest model that has one. Implemented for the loose, snapshot, and strict-serial models. A nice bug: an early version let one transaction commit at the exact instant another started, sneaking through the boundary to claim non-visibility. Requiring distinct event instants closed it.

Result: agreement on five of six. Both call the headline write-skew case "snapshot isolation," matching the textbook. The disagreement — G2-item — has the standard tool saying "strict serial" and our engine saying "snapshot." Not a contradiction. The standard tool looks for a particular kind of cycle and, failing to find one, defaults to the strictest verdict it couldn't disprove. Our engine constructs an actual snapshot-consistent assignment. One says "I couldn't disprove the strict reading"; the other says "here's a positive proof of the looser reading." Both right; different reasoning powers. *That's the frontier the original conversation was about.*

### 2026-04-26 — A kill verdict gets overturned, two experiments come back

The red team finished reviewing yesterday's "locality" scout — the one that had narrowly killed two related experiments at a 1.93 ratio, just under our 2.0 bar — and the kill verdict didn't survive. Three independent attacks all flipped it. Bigger sample at the same random seed: ratio jumped to nearly five. Sweep across ten different seeds at the original sample size: nine of the ten passed the bar, with ratios ranging from three to twenty-one. More natural test perturbations (shuffling existing operations rather than the original "flip a read into a write," which turns out to be unusually destructive): the ratio exploded past forty. Honest reading — the boundary in test-shape-space *is* locally clustered, and clustered substantially. The two experiments dropped yesterday on this scout's evidence are back on the active list.

This is the second consecutive red-team review that has materially changed the picture. Yesterday it punctured a flashy headline and exposed a framework blind spot we then patched. Today it pulls two killed ideas out of the trash. The discipline is paying for itself, repeatedly — and in both directions: positive claims get deflated, negative claims get unmade.

The deeper lesson is about pre-registration. Setting a numeric bar before running an experiment is good, but the *measurement* of whether you cleared the bar has its own variance. At our original sample size, the seed-to-seed wobble in this estimate was roughly ten times larger than the bar itself. The bar was reasonable; the measurement at that size couldn't tell above-bar from below-bar reliably. Future re-runs of borderline probes will use larger samples and average across seeds before calling a verdict.

### 2026-04-25 — Fixes land, the headline survives in honest form, and a resurrected experiment delivers
We acted on yesterday's red-team findings. Two concrete improvements went into the framework, then we re-ran what the red team had bruised, plus one new experiment that had been knocked out twice and was due for a real run.

The first improvement was a new verdict the judge can hand down: "the test never really ran." It fires when one of the test transactions didn't get to do any reads — for example, because SQLite's database-wide writer lock blocked it from the very start. Previously these runs were lumped in with "no bug happened," which falsely credited SQLite for preventing bugs it never even had a chance to commit. Now they're plainly labeled as "we didn't actually exercise the workload here." The second improvement plugs a more embarrassing hole: the judge now asks the database directly, after every run, whether any committed writes actually stuck. A do-nothing fake database — one that returns zero for every read and silently throws away every write — used to look indistinguishable from a real, struggling PostgreSQL. Now it's clearly tagged "this database isn't persisting anything," and the framework reliably tells the two apart. We tested this with a deliberate fake stub, and it works.

Re-running the three-database matchup with the sharper judge: the headline result — every single one of twenty-three workloads produced exactly the textbook outcome — survives. The numbers haven't moved. But the labels are now honest. SQLite's twenty-three perfect scores are now correctly marked "test never really ran" rather than "no bug." PostgreSQL in its loose mode shows the expected bugs. PostgreSQL in its strict mode shows the expected zero. The framework still cleanly separates the three databases — but it's now honest about what it's actually measuring in each case.

A new experiment also delivered. The question: do three different logic puzzle engines actually disagree on test problems, or do they always reach the same answer? An early scout had said they always agreed, so the comparison looked pointless; a red team review of that scout found bugs in our test and overturned the kill. Run properly today, across twenty test problems and three engines, the engines disagreed on the answer roughly half the time — well above our bar for "this is a real axis of variation." The interesting nuance: one of the three engines is the odd one out, and the other two always agree with each other. So "different engines find different answers" really means "this one engine versus the other two."

Why this batch matters. The red team caught a real bug in our framework and a real blind spot, and we fixed both. The earlier headline now stands on more honest footing. And an experiment that had been killed and resurrected delivered cleanly. Two days running, the discipline is paying for itself.

### 2026-04-25 — Red team strikes again, and a flashy claim shrinks
The red team finished reviewing yesterday's three-database matchup and a chunk of the headline didn't survive. Second time the discipline has caught us inflating a result — exactly its job.

What held up: the judge (the code that decides whether a database showed an anomaly) does real work — swap in one that always says "fine" and the count goes to zero; one that always cries wolf and it balloons. The three databases are genuinely separate connections, confirmed by sentinel values. PostgreSQL's strictest mode really does catch and abort the troublesome workloads.

What didn't: SQLite's perfect score was a side effect of its database-wide writer lock — on every workload, the second transaction was blocked before it could read or write anything. We called that "legal," but the truthful label is "the second transaction never ran." So we didn't actually test SQLite's isolation at all. Sharper version: the red team built a fake database that returns zero for every read and never aborts, and our framework classified it as identical to PostgreSQL relaxed. A second stub returning the other transaction's value got classified as strict. The comparison really detects "did this database abort one of the transactions?" — which correlates with isolation strength but isn't the same thing. The relaxed-mode verdict, meanwhile, is determined almost entirely by the *shape* of the workload.

Honest restatement: our generator produces workloads designed to expose write skew (see Glossary); PostgreSQL relaxed permits it, strict aborts it, both as documented. We haven't shown the framework can distinguish *isolation implementations* — only that on workloads built to expose a known difference, the difference shows.

Fixes are concrete. A judge separating "no anomaly" from "database refused to run the workload" closes the SQLite hole. A bug-injection test closes the stub hole.

Why this is a good day: two days, two inflated claims caught before anything was built on top. Exactly what the discipline buys.

### 2026-04-25 — Five scouts, two results, and one resurrection
We ran the second tier of experiments the planned way — each preceded by a short, cheap scout designed to kill the idea fast if its premise didn't hold up. Five scouts went out: two greenlit, two killed, one greenlit a result a red team later partly overturned.

The cleanest win was the head-to-head database comparison: twenty-three workloads against three databases — clean baseline, loose mode, strict mode — and every one produced exactly the textbook pattern. A red team is currently kicking the tires.

The second result was more modest. A near-instant check that throws out workloads provably unable to expose any bug works correctly (it never wrongly excluded an interesting one), but only catches about one in seven — below the one-in-four bar we'd promised ourselves. Sound framework, small payoff at this scale.

Two ideas were killed. One assumed workloads near the legal-versus-buggy boundary would cluster usefully; they do, but just under our pre-set bar. Another assumed wider concurrency would surface more bugs; the scout found variation comes from workload *shape*, not concurrency width. Both kills land just under their thresholds — the awkward side of pre-registering. The bars stand; experiments dropped.

The most interesting story flipped. A scout had reported three logic-puzzle engines all give the same answer, so comparing them seemed redundant. A red team found the test problem was too narrow — with wider inputs the engines genuinely disagree — and that one of them had a real bug in our code, silently dropping a constraint in a corner case. Fixed; the comparison is back on the active list. Exactly what red teams are for.

Round shape: one strong, one weak, two kills, one resurrection, one real bug fixed.

### 2026-04-25 — The fixes land, and the smaller story holds up
We applied yesterday's three red-team fixes and re-ran the headline matchup. All three patches went in cleanly, and the picture that emerged is more honest, more interesting, and still good news.

The first patch was unglamorous but important: the logic puzzle solver's answer was previously being computed and then thrown on the floor by the very piece of code that was supposed to act on it. Now the answer actually decides whether a test workload is kept or rejected. The second patch was the big one — a new test designer that hands the solver an open question ("invent a workload that could expose this specific bug") instead of a closed one ("here's a workload, does it look okay?"). The third patch was about fairness: the random opponent we'd been comparing against was almost comically clueless, generating workload shapes that couldn't possibly trigger the bug. The new "smart random" baseline at least uses two transactions with reads and writes — the bare minimum any reasonable random tester would have.

The new numbers tell a cleaner story. The original silly random approach triggered the bug roughly a third of the time we'd previously claimed. The smarter random baseline does about twenty percent. Both the old templated method and the new genuinely-solver-driven method hit the bug every single time. Against the fair opponent, that's a five-times advantage — not the twenty-times we'd originally bragged about, but well above the bar we set ourselves before starting.

The genuinely interesting finding is the diversity gap. The old templated method cycles through ten distinct test shapes per twenty-five trials. The new solver-driven method finds seventeen — about seventy percent more variety. So the solver's contribution is now visible: it isn't finding *more* bugs (we were already at the ceiling), but it's finding *more paths* to those bugs. That's a real, measurable benefit we couldn't show yesterday.

One small bump while writing the new designer: for one of the two bug types, the solver kept proposing workloads that the database's strict mode would correctly reject before the bug had a chance to surface. We added a tiny extra hint — that the two transactions in the workload should write to different keys — and the problem went away. A nice example of how a little structural guidance saves a lot of trial-and-error.

The negative controls, the databases that are *supposed* to refuse to show the bug, stayed clean across all four methods. So the measurement remains honest. The corrected pitch — "structured testing beats fair random by five times, and the solver buys us seventy percent more variety" — is the one we'll build on from here.

### 2026-04-25 — Red team pokes holes, and we're glad they did
We deliberately attacked yesterday's headline result to see how much of it would hold up. Five different sabotage attempts were run, then everything was put back the way it was. The findings are a mix of relief and humility.

What held up: the bug-spotting judge is doing real work, not waving everything through. When we replaced it with a judge that always says "everything looks fine," the bug count crashed to zero; when we replaced it with one that always says "I see a bug," the count ballooned. So the measurement itself is honest. We also confirmed that the bugs really do come from running transactions that overlap in time — force them to run one after the other and the bugs vanish, which is exactly what the textbook says should happen. And even after every attack, our smart method still beat random by more than the margin we'd promised ourselves we'd need.

What didn't hold up: the most flattering part of the story. We've been calling this "logic-solver-guided test design," but it turns out the solver's answer is being thrown away by the very piece of code that's supposed to use it. The actual test shapes — "two transactions, each one reads two keys and writes one" — were written by a human, not discovered by the solver. The solver is along for the ride, not steering. That's the single most important thing we learned today, and it means a key claim in our pitch is currently more aspirational than real.

The flashy "twenty times better than random" number also doesn't survive a fair fight. Our random opponent was very naive — it generated completely arbitrary workloads, including many shapes that couldn't possibly trigger the bug we were hunting. A slightly smarter random opponent, one that at least knows roughly what the bug looks like, closes most of the gap. The honest number is more like four times better, not twenty. That still beats our pre-set bar of two times, so the core finding holds — but the headline was misleading.

A small bonus puncture: we'd quietly assumed our smart method explored a wider variety of test shapes than random. It doesn't. It cycles through nine distinct shapes; random produces twenty. Doesn't change the bug-finding result, but it weakens a side claim we'd been making.

Why this is a good day, not a bad one. The whole point of running cheap probes early is to catch flawed premises before we sink days into experiments built on top of them. We caught the flawed premise on day one. The fix is clear: make the solver actually invent the test shape instead of receiving one. Then re-run the comparison against a fairer opponent. The result will probably be smaller and less flashy, and that's fine — it'll be real.

### 2026-04-25 — First real results, and they're remarkably clean
Today we ran the first three real experiments back-to-back. All three cleared their pre-registered bars for "strong success" — meaning we wrote down ahead of time what would count as a convincing win, and the results came in well past those lines.

The first experiment was the headline matchup: twenty random test workloads versus twenty logic-guided ones, run against three databases. We'd promised ourselves we'd call it a win if the smart method found the bug at least twice as often as random. In fact, the smart method found the bug every single time, and the random method found it once in twenty tries — a 20× gap. Neither method raised false alarms on the clean baseline database or on the strict setting that's supposed to catch the bug, which means the result is real signal, not noise.

The second experiment asked whether we could *aim* the smart method at one specific kind of bug rather than bugs in general. The answer was a tidy yes: when we asked for one type, we got that type 100% of the time and the other type 0% of the time. The targeting works exactly as designed.

The third experiment was the only one that doesn't talk to a database at all — it's a counting question. For one small fixed test shape, how many legal histories exist, and how many of them contain the bug? The answer was 130 total legal histories, 60 of which contain "write skew." That's a theoretical ceiling — the best any sampling method could do on that exact shape — and our actual harness, which forces overlapping execution, pushes past it because overlap is a stricter condition than mere legality.

A small bump along the way: our database driver originally got stuck because two of our own test transactions deadlocked over the same row. We fixed it by giving every query a short patience limit, after which a stuck query gives up and the transaction is marked failed. After that, the whole campaign now finishes in seconds.

One honest caveat. A 20× gap is unusually clean for a research finding, and unusually clean results often mean the comparison itself was easier than the harder question we ultimately care about. Our random method generates fully arbitrary workloads, but a smarter random method would aim at known bug-shaped patterns, which would close some of the gap. So today is a strong Day 1, not a final verdict.

### 2026-04-25 — The pipeline works end-to-end
We finished the foundation layer — the four pieces of plumbing that every experiment will share — and ran our first real probe through it. The probe targeted a classic bug called "write skew," where two people change different things at the same time based on a shared assumption nobody else can break. We made three predictions and all three held: SQLite refused to allow the bug, PostgreSQL's loose mode allowed it (and our judge correctly flagged it), and PostgreSQL's strict mode caught and aborted it. This is the strongest evidence yet that the whole approach is sound, and it fully validates the earlier pivot away from a deliberately-broken test database.

### 2026-04-25 — Three big decisions, and a cleaner test plan
We settled how we'll measure success (just stopwatch time on this laptop — local computing is essentially free), how we'll save results (a simple append-as-you-go text format), and, most importantly, what databases we'll test. Originally we planned to build a deliberately broken database to test against, but the critic pointed out that this would let us "find" bugs we'd planted ourselves — not convincing. Instead, we'll use SQLite as a clean baseline (it shouldn't show any bugs, which proves our method isn't crying wolf) and PostgreSQL in one of its looser settings (which is documented to allow certain anomalies, giving us real bugs to catch). We also wrote down the order in which everything has to be built, and found that a big chunk of the work can run in parallel once the foundation is done.

### 2026-04-24 — Tools and data in place
We installed four different logic-puzzle-solving engines (so we can compare them later), the standard Python toolkit for crunching numbers, and the drivers needed to talk to databases. A small end-to-end test confirmed all four solvers agree on a sample problem. We also pulled down two small public datasets of known database test cases, and typed up six classic textbook examples by hand to use as a sanity check.

### 2026-04-23 — Plan reviewed and trimmed
A critic agent read our twelve-experiment plan and flagged real problems: a few experiments leaned on shaky assumptions, and the timelines were roughly three times too optimistic for a weekend. We responded by adding short preliminary checks before each big experiment — if the check fails in an hour or two, we drop that experiment and move on. Three experiments got moved to a "someday" list rather than being attempted this weekend.

### 2026-04-22 — From thesis to portfolio
Jess's research thesis was expanded into twelve small experiments, each attacking the core question from a different angle. The portfolio spans five distinct dimensions of variation, so the breadth is real rather than cosmetic.

## Glossary
- **Anomaly** — a moment when a database breaks one of its own promises about how it handles many users at once. Often invisible until much later.
- **SMT solver** — a logic puzzle solver. You give it a set of rules and it tells you whether some combination of facts can satisfy all of them at once. We're using it to design test cases.
- **Jepsen** — a well-known open-source tool that finds database bugs by hammering them with random workloads. Our project asks whether we can do better than random.
- **Workload** — a sequence of database operations (reads, writes, updates) used as a test.
- **Fast-fail probe** — a short, cheap test we run before committing to a bigger experiment, to check whether the bigger experiment is likely to pay off.
- **Write skew** — a specific kind of database bug where two people change different things at the same time, each relying on an assumption the other one quietly invalidates.
- **Pre-registered success bar** — a promise we make to ourselves *before* running an experiment about what result would count as convincing. It stops us from quietly moving the goalposts after we see the data.
- **Theoretical ceiling** — the best score any method could possibly get on a problem, computed by reasoning rather than by running the method. Useful as a sanity check.
- **Red team** — a deliberate effort to attack our own results, trying to find ways the numbers might be misleading or the method might be cutting corners. Better that we find the holes than someone else.
- **Smart random** — a fairer version of the random-testing baseline. Instead of generating completely arbitrary workloads, it at least uses the rough shape of the bug being hunted, so the comparison reflects what a competent engineer would actually try.
- **Workload diversity** — how many distinct test shapes a method produces across many trials. More diversity means more independent paths to the same bug, which is a sign the method isn't just memorizing one trick.
- **Predicate read** — a database question that asks "give me all rows matching this condition" rather than "give me the row at this exact key." The textbook theory the central experiment is built on is specifically about these questions.
- **Phantom read** — a textbook bug where one transaction asks the same predicate question twice and gets two different sets of rows back, because someone else inserted or removed a matching row in between.
- **Closed-world assumption** — a simplifying premise where the universe of possible values is small, fixed, and fully known in advance. Some predicate-checking algorithms only work under this premise; ours doesn't need it.
- **INSERT and DELETE** — operations that create a brand-new row or destroy an existing one, as opposed to changing the value of a row that already exists. Phantoms are most natural to describe in terms of INSERT.
- **Schedule-driven driver** — a piece of test harness that runs a specific, ordered list of database events ("transaction zero starts; transaction one starts; transaction zero reads; transaction one inserts; ...") rather than letting transactions interleave freely. Used to reproduce textbook scenarios on demand.
- **Strict-serializable / serializable** — the two strongest correctness models. Serializable means the result is consistent with *some* one-at-a-time ordering of the transactions; strict-serializable additionally requires that ordering to respect real-time order (a transaction that finished before another started must come first in the ordering).
- **Property test** — a test that asserts a general rule ("for every input shaped like X, the system should obey rule Y") and then checks the rule against thousands of randomly-generated inputs. Stronger than a hand-picked example because it catches whole classes of regressions, not one specific scenario.
- **Convergence (in red-team review)** — the point at which a fresh adversarial attacker, given the latest claims, finds nothing new to break. Not a proof of correctness, but the strongest informal signal the project can produce that the obvious holes are closed.
- **Hidden-state story** — one specific account of what every row in the database held at every moment, consistent with what the test actually observed. When a query says "no rows matched," there are usually many different hidden-state stories that fit: each row might have been absent, or held a value that didn't match. Each story produces a different shape of dependency between transactions.
- **Family of consistent stories** — the *set* of all hidden-state stories that fit the same observed history. The new project framing treats this set as the object of study: instead of asking "is this one story legal?", ask "what is true across every story in the family?" and "how big is the family at each correctness level?" The constraint-solving substrate the project already built turns out to be a natural way to represent the family symbolically.
- **Experiment-guider** — the tool the project is now aiming to build. Given an ambiguous database observation, it figures out which questions across the family of consistent stories are already pinned down ("forced") and which are still open ("free"), then proposes follow-up workloads that would cut the open questions down the fastest, runs them, and folds the new evidence back in.
- **Pure update** — a transaction that changes the value of a row some *other* transaction created, without inserting or deleting anything itself. The textbook says this is fine in a normal serial ordering. The project's verdict-passer was silently rejecting it across all four correctness levels — the soundness bug now tracked as Hypothesis 18.
- **Phase 1 (substrate hardening)** — the project segment, now closed, in which four parallel teams each shored up one piece of the verdict-passer (insert/delete ordering, the H18 pure-update fix, story-counting algebra, bridge-fairness audit) through repeated rounds of expansion and red-team review until each team's claims survived a fresh attacker.
- **Phase 1 GATE** — the explicit pass/fail check the project committed to before starting the experiment-guider build: the substrate must be sound across all known patterns the guider will rely on, demonstrated by both hand-built boundary corpora and large random property-test runs. As of 2026-05-02 the gate is GREEN.
- **Self-write read-back** — the case where a single transaction writes a value to a key and then reads that same key back later in the same transaction, expecting to see its own write. A normal database always allows this; the project's verdict-passer had a gap where, for transactions that didn't *insert* any row at the start, this read-back wasn't being recognized. Closed by a new helper added in Team B's round-5 H18 fix.
- **Strict-real-time level** — the strongest correctness level the verdict-passer recognizes: a one-at-a-time ordering of transactions that also respects wall-clock real-time order between non-overlapping transactions. A natural place to demand stricter rules than at the merely *serializable* level, which only requires *some* one-at-a-time ordering. Team A's round-4 narrowing fires its insert/delete ordering rule only at this strict-real-time level.
- **Forced position / free position** — vocabulary the experiment-guider uses to describe an ambiguous observation. A *forced* position is one where every consistent hidden-state story agrees on the same answer — that piece of the past is pinned down. A *free* position is one where the stories disagree — that piece is still open. The guider's job is to ask follow-up questions that turn free positions into forced positions.
- **Probe ranker** — the part of the experiment-guider that scores candidate follow-up workloads by how much they would shrink the family of consistent stories. Three probe shapes: read a single open position directly, ask a partitioning question that splits the candidate set in half, or inject a real-time ordering edge between transactions. Each probe gets a Shannon-style information-gain score; the highest-scoring one is run next.
- **Information gain** — a way of scoring a follow-up question by the expected drop in uncertainty about the family of consistent stories once the answer is known. Borrowed from information theory; a question that always returns the same answer scores zero, a question that splits the family evenly scores one.
- **Snapshot window** — the moment in real time when a transaction reads its consistent view of the database. A probe that arrives *during* an ambiguous transaction's snapshot window gives evidence about what that transaction must have seen; a probe that arrives only after the transaction has already committed cannot.
- **Repeatable-read vs. read-committed** — two of the database's named correctness settings. Read-committed only promises that a transaction never sees half-finished work from someone else. Repeatable-read additionally promises that if a transaction reads the same row twice, it sees the same answer both times — equivalent to taking a single snapshot of the database when the transaction starts. The Phase 2 round-3 rework discovered that the experiment-guider's narrowing step assumes this snapshot semantics; running the demo under read-committed silently broke the assumption, and switching to repeatable-read fixed it.
- **Phase 2 (experiment-guider build)** — the project segment, now closed, in which the experiment-guider was built on the hardened substrate, in three rounds: structured forced-vs-free output, probe ranker by information gain, end-to-end demo against PostgreSQL. The first attempt at the demo wired up cleanly but didn't narrow; the rework switched to repeatable-read and merged the probe's read into the original transaction, producing literal narrowing on real-database evidence.
- **Phase 3 (project close)** — the final project segment, in which the central findings document was rewritten to tell the full three-chapter arc and the project journal recorded its terminal state.
