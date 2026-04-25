# Project Status & Learnings

## In one paragraph
Databases promise that when many people use them at the same time, nothing weird will happen — your data won't get scrambled, your edits won't quietly vanish. Sometimes those promises break in subtle ways called *anomalies* (see Glossary). The usual way to hunt for these bugs is to throw random work at a database and see if it cracks. We're trying something different: we're using a *logic puzzle solver* (technically an "SMT solver" — see Glossary) to design test workloads that sit right on the edge of breaking the rules, on purpose. The hypothesis is that clever, tailored tests will find bugs faster than random ones. This is a weekend-scale proof of concept, not a finished product.

## Where we are right now
A red-team review took yesterday's tidy "twenty times better than random" result and gave it a thorough shaking. Some of it survived, some of it didn't. The good news: the judge that decides whether a database run actually shows a bug is doing real work — swap it out and the numbers fall apart, exactly as they should. The targeted approach really does beat random by a comfortable margin, well past the bar we set ourselves. The bad news: the headline number was inflated by an unfair comparison, and the most exciting-sounding part of our pitch — that a logic puzzle solver is *designing* the tests — turned out to be largely cosmetic. The solver is being called, but its answer is currently being ignored; the test shapes are actually being written by hand. The honest advantage is closer to four times better than random, not twenty.

## What's coming next
- Rewrite the test designer so the logic puzzle solver genuinely chooses the shape of each test — what operations to run, how many, on which keys — instead of just rubber-stamping a hand-written template.
- Re-run the headline experiment with the rewritten designer and a smarter random opponent that knows the rough shape of the bug it's hunting for.
- Expect a smaller win this time, but a more honest one. A real four-times advantage we can defend is worth more than a twenty-times advantage that doesn't survive scrutiny.

## What we've learned (journal)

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
