"""Hand-typed textbook anomaly fixtures.

Each fixture is a named history with the anomaly class it exhibits and
the isolation levels it violates. Sourced from Adya 1999 (PhD thesis)
and Cerone, Bernardi, Gotsman 2015 (atomic visibility).

Used as ground-truth unit tests for the SMT encoding: every encoding
in the project must classify these correctly. A new encoding that
disagrees with one of these is an encoding bug, not a finding.

Schema (one fixture):
  name:        canonical name
  source:      paper + section reference
  description: one-line plain-English summary
  transactions: ordered list of {tid, ops}
                ops are tuples: ('r', key) | ('w', key, val) |
                                ('rp', predicate) | ('wp', predicate, val)
  schedule:    list of (tid, op_index) in commit-equivalent order
  exhibits:    list of anomaly names
  violates:    list of isolation levels this history violates
  legal_under: isolation levels under which it is legal

Operation conventions:
  - keys are integers (keyspace 1..N)
  - values are integers
  - reads return the most-recent committed write under SI; this is
    a property of the schedule, not stored in the history
"""

from dataclasses import dataclass, field

@dataclass(frozen=True)
class Fixture:
    name: str
    source: str
    description: str
    transactions: tuple   # tuple of (tid, tuple-of-ops)
    schedule: tuple       # tuple of (tid, op_index) — commit/visibility order
    exhibits: tuple
    violates: tuple
    legal_under: tuple = field(default=())

# ---------------------------------------------------------------------------
# Long Fork — Adya §3.2.2
# Two transactions T1, T2 each write one disjoint key. Two readers T3, T4
# observe the writes in *different orders*. Forbidden under SI; allowed
# under read-committed.
# ---------------------------------------------------------------------------
LONG_FORK = Fixture(
    name="long-fork",
    source="Adya 1999 §3.2.2",
    description="Two readers observe two disjoint writes in opposite orders",
    transactions=(
        (1, (('w', 1, 1),)),
        (2, (('w', 2, 1),)),
        (3, (('r', 1), ('r', 2))),  # sees x=1, y=0
        (4, (('r', 1), ('r', 2))),  # sees x=0, y=1
    ),
    schedule=((1, 0), (3, 0), (3, 1), (2, 0), (4, 0), (4, 1)),
    exhibits=("long-fork",),
    violates=("SI", "SER"),
    legal_under=("RC",),
)

# ---------------------------------------------------------------------------
# Write Skew — Adya §4.2 / Berenson "A Critique of ANSI SQL Isolation Levels"
# Classic doctor-on-call. Each transaction reads a predicate, finds it
# satisfied, and writes such that the predicate would no longer hold —
# but the writes are on different rows, so SI permits both.
# ---------------------------------------------------------------------------
WRITE_SKEW = Fixture(
    name="write-skew",
    source="Berenson et al. 1995 §4.4 / Adya §4.2",
    description="Two txns each invalidate the other's read predicate; SI permits, SER forbids",
    transactions=(
        # Distinct non-zero write values so the synthesized read values
        # distinguish "before any write" (= 0, the initial) from
        # "after this tx's write."
        (1, (('r', 1), ('r', 2), ('w', 1, 100))),
        (2, (('r', 1), ('r', 2), ('w', 2, 200))),
    ),
    schedule=((1, 0), (1, 1), (2, 0), (2, 1), (1, 2), (2, 2)),
    exhibits=("write-skew", "G2-item"),
    violates=("SER",),
    legal_under=("SI", "RC"),
)

# ---------------------------------------------------------------------------
# Read Skew (G-single) — Adya §3.2.1
# A reader observes a write, then re-reads a related key and sees a
# stale value relative to that write's transaction.
# ---------------------------------------------------------------------------
READ_SKEW = Fixture(
    name="read-skew",
    source="Adya 1999 §3.2.1 (G-single)",
    description="Reader sees inconsistent snapshot across two reads",
    transactions=(
        (1, (('w', 1, 1), ('w', 2, 1))),
        (2, (('r', 1), ('r', 2))),  # sees x=0, y=1
    ),
    schedule=((2, 0), (1, 0), (1, 1), (2, 1)),
    exhibits=("read-skew", "G-single"),
    violates=("SI", "SER"),
    legal_under=("RC",),
)

# ---------------------------------------------------------------------------
# G2-item — Adya §4.1
# Anti-dependency cycle through item reads and writes. Generalizes write
# skew when more than two transactions are involved.
# ---------------------------------------------------------------------------
G2_ITEM = Fixture(
    name="g2-item",
    source="Adya 1999 §4.1",
    description="Anti-dependency cycle on items (two-transaction instance)",
    transactions=(
        (1, (('r', 1), ('w', 2, 100))),
        (2, (('r', 2), ('w', 1, 200))),
    ),
    schedule=((1, 0), (2, 0), (1, 1), (2, 1)),
    exhibits=("G2-item",),
    violates=("SER",),
    legal_under=("SI", "RC"),
)

# ---------------------------------------------------------------------------
# Lost Update — Adya §3.2.3 / Berenson
# Two concurrent read-modify-writes; one's update is silently dropped.
# Under proper SI this is detected as a write-write conflict and one txn
# aborts. A weakened SUT may permit it.
# ---------------------------------------------------------------------------
LOST_UPDATE = Fixture(
    name="lost-update",
    source="Berenson et al. 1995 §4.2",
    description="Concurrent RMW where one write overwrites the other",
    transactions=(
        (1, (('r', 1), ('w', 1, 100))),
        (2, (('r', 1), ('w', 1, 200))),
    ),
    schedule=((1, 0), (2, 0), (1, 1), (2, 1)),
    exhibits=("lost-update",),
    violates=("SI", "SER"),
    legal_under=("RC",),
)

# ---------------------------------------------------------------------------
# Aborted Read (G1a) — Adya §3.2.1
# A reader sees a value written by a transaction that later aborts.
# ---------------------------------------------------------------------------
ABORTED_READ = Fixture(
    name="g1a-aborted-read",
    source="Adya 1999 §3.2.1 (G1a)",
    description="Reader observes value from a transaction that aborts",
    transactions=(
        (1, (('w', 1, 999), ('abort',))),
        (2, (('r', 1),)),  # sees x=999 even though T1 aborted
    ),
    schedule=((1, 0), (2, 0), (1, 1)),
    exhibits=("G1a",),
    violates=("RC", "SI", "SER"),
    legal_under=(),
)

# ---------------------------------------------------------------------------
# Phantom Read — Adya §4.4.1
# A predicate-read sees a different set of rows on the second read of the
# same predicate within a single transaction, because another transaction
# committed a row matching the predicate in between. Forbidden under SI
# (snapshot is fixed at tx start); permitted under RC.
#
# Encoding: T1 reads "v != 0" twice. T2 writes a previously-zero key with
# a non-zero value. T1's second read should match the first under SI.
# ---------------------------------------------------------------------------
PHANTOM_READ = Fixture(
    name="phantom-read",
    source="Adya 1999 §4.4.1",
    description="Predicate read returns different sets on re-read within same tx",
    transactions=(
        # T1 reads predicate "v != 0", then T2 commits a write,
        # then T1 reads the predicate again. Second read should equal first
        # under SI (snapshot fixed); may differ under RC.
        # Op kinds: 'pr' = predicate-read with predicate tuple in position 1.
        (1, (('pr', ('neq', 'v', 0)), ('pr', ('neq', 'v', 0)))),
        (2, (('w', 1, 100),)),
    ),
    # Schedule: T1 first read at pos 0; T2 writes at pos 1; T2 commits at 2;
    # T1 second read at pos 3; T1 commits at 4.
    schedule=((1, 0), (2, 0), (1, 1)),
    exhibits=("phantom-read", "G-single"),
    violates=("SI", "SER"),
    legal_under=("RC",),
)


ALL = (LONG_FORK, WRITE_SKEW, READ_SKEW, G2_ITEM,
       LOST_UPDATE, ABORTED_READ, PHANTOM_READ)
BY_NAME = {f.name: f for f in ALL}
