# Red-Team Review: INSERT/DELETE Additions to E13

**Reviewer:** hostile-mode session
**Date:** 2026-04-23
**Scope:** OpKind.INSERT / OpKind.DELETE additions, DELETE_SENTINEL=-1
encoding choice, elle-bridge passthrough, boundary-corpus regression.

## Conclusions to attack

1. INSERT correctly handled by E13; agrees with closed-predicate.
2. DELETE correctly handled via DELETE_SENTINEL=-1; agrees with closed-predicate.
3. DELETE_SENTINEL=-1 won't collide because generators emit positive only.
4. Boundary corpus 12/12 textbook-correct after additions.

## Baseline confirmation

Ran `scripts/e13_boundary_map.py`: 12/12 cases match expected.
Confirms regression check (4) passes.

## Attacks performed

(Each attack records: setup, observation, restoration of any mutated file.)

