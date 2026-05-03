# Install Notes & Friction Map

Status of dependencies for the 12 experiments in `docs/plans/PLAN.md`. Generated
during the initial dep sweep on macOS arm64 (Tahoe 26.3), Python 3.14
from Homebrew, in a project-local `.venv/`.

## What's installed and verified

All four reasoning backends are tested end-to-end on a shared
3-node dependency-graph problem (`acyclic → sat`, `cyclic → unsat`)
and ApproxMC counts a tiny model-counting problem correctly.

| Backend     | Source                       | Verified |
| ----------- | ---------------------------- | -------- |
| Z3          | `z3-solver` wheel            | ✓ sat/unsat |
| cvc5        | `cvc5` wheel                 | ✓ sat/unsat (needs `produce-models` opt) |
| Yices2      | `yices` wheel + brew lib     | ✓ sat/unsat |
| ApproxMC    | `pyapproxmc` (built from src)| ✓ correct count of (x1∨x2∨x3) = 7 |

Scientific stack (numpy, scipy, sklearn, pandas, matplotlib),
graph (networkx), DB drivers (psycopg, pymysql), runtime utilities
(pytest, tqdm, tabulate) all installed from wheels for cp314 arm64.

Reproduce with:

```
brew install python@3.14 yices2
/opt/homebrew/opt/python@3.14/bin/python3.14 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Per-experiment readiness

| Experiment | Tooling status | Outstanding friction |
| ---------- | -------------- | -------------------- |
| E1  edge-proximate fuzzing      | **Ready** — Z3 + sqlite3 (stdlib) | None |
| E2  solver portfolio            | **Ready** — Z3 + cvc5 + Yices all live | Need a shared SMT-LIB encoding so the encoding isn't 3× hand-coded; trivial design item |
| E3  tracer-bullet local search  | **Ready** | None |
| E4  MCMC / annealing            | **Ready** — numpy is enough | None |
| E5  motif coverage              | **Ready** — networkx for motif matching | None |
| E6  HB-DAG synthesis            | **Ready** — networkx for antichain enumeration | None |
| E7  manifold learning           | **Ready** — sklearn first, defer torch unless needed | None |
| E8  impossible-state KB         | **Ready** — networkx isomorphism + Z3 unsat | None |
| E9  bounded saturation + #SMT   | **Ready** — pyapproxmc + Z3 with blocking clauses | None |
| E10 Elle cross-check            | **Blocked** | See "Elle" below |
| E11 differential SUTs           | **Partial** — Python drivers ready, no servers | See "DB servers" below |
| E12 multi-clock timestamps      | **Ready** — Z3 integers + custom skew constraints | None |

Eleven of twelve experiments can start coding immediately. Two
have non-Python prerequisites worth handling separately.

## Outstanding friction

### Elle (blocks E10)

Elle is a Clojure library
([jepsen-io/elle](https://github.com/jepsen-io/elle)). System has JVM
(`/usr/bin/java`) but no Clojure CLI or Leiningen.

Options, ranked:

1. **Install Clojure CLI** (`brew install clojure`) and shell out to a
   small `deps.edn` project that imports Elle. JSON in / JSON out
   between Python and Clojure. Lowest effort, full Elle fidelity.
2. **Run Elle as a JAR.** Build once with `clj -T:build uber`, then
   invoke it as a subprocess from Python. Avoids needing the Clojure
   CLI at runtime.
3. **Reimplement just SI cycle detection in Python.** Thesis already
   says this is acceptable for the POC. Faster to build than (1) or
   (2), but for E10's "independent oracle" claim to mean anything we
   want a *different* implementation than ours — so this option
   weakens the experiment by design.

Recommendation: option (1) when E10 is queued. Defer until E1 is
running, since E1 only needs our own minimal SI checker per the
thesis.

### DB servers (partial-blocks E11)

Python drivers are installed but no servers are running. For E11 we
need at least two SUTs claiming the same isolation level. SQLite is
already there (one SUT). For the second SUT:

| Option       | Install cost              | Notes |
| ------------ | ------------------------- | ----- |
| PostgreSQL   | `brew install postgresql@16` (~150 MB) | Best documented SI implementation; preferred reference per thesis |
| MySQL/MariaDB| `brew install mariadb` (~250 MB)       | Useful for weakly-advertised SI but config-fiddly |
| CockroachDB  | `brew install cockroach` (~200 MB)     | Distributed SI; requires running a node |
| Docker compose | already have docker      | One-shot Postgres + Cockroach; cheaper to teardown but slower per run |

Recommendation: Postgres natively (no Docker overhead per query) for
the first multi-SUT cut. Cockroach later for E12 since it actually
exposes clock semantics in the way E12 wants to attack.

## Known annoyances (not blockers)

- **cvc5 default options.** `produce-models` is off by default; must
  set it explicitly or `getValue` raises. Not a problem, just a paper
  cut — wrap once in our solver-portfolio shim.
- **Yices status codes are integers.** SAT=3, UNSAT=4, UNKNOWN=2.
  Wrap in our shim and translate to a common enum so E2 isn't
  comparing apples to "the integer 3".
- **Yices `Yices.version` is an attribute, not a method.** The other
  backends expose it as a method. Cosmetic; shim handles it.
- **Python 3.14 wheel availability.** All scientific deps had wheels.
  If we ever add `torch` (for E7's NN variant), check ahead of time;
  PyTorch can lag on new minors.

## What to add to `.gitignore` when this becomes a repo

```
.venv/
__pycache__/
*.pyc
.pytest_cache/
```
