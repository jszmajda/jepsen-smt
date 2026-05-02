"""F1 regression guard — docstring/code consistency lint.

R2 (RED_TEAM_H10_BRIDGE_R2.md) found that the F1 fix was a docstring
snapshot, not a regression guard: re-adding `[:mod m t]` to the
"Supported translations" block of `translate-predicate`'s docstring,
or adding a silently-mistranslating `mod` arm, was undetectable by
the audit.

This lint scans `classify.clj` and verifies, for the function
`translate-predicate`:

  1. Every predicate name listed in the docstring's "Supported
     translations:" block has a corresponding `cond` arm in the
     function body.
  2. Every predicate name appearing in a `cond` arm of
     `translate-predicate` is mentioned in the docstring's
     "Supported translations:" block.

If either invariant is violated, the lint exits non-zero with a clear
message naming the predicate and the side that diverged.

Run:
  python3 scripts/h10_bridge_audit/lint_translate_predicate.py

Exit codes:
  0 — docstring and code agree.
  1 — drift detected (printed to stderr).

Mutation demos this catches (R2 RED_TEAM):
  - M1: re-adding `[:mod m t]` (or any other name) to the docstring
    without an arm in the body — caught (docstring-only mention).
  - Adding a `mod` arm to translate-predicate without listing it in
    the docstring — caught (code-only mention).

Mutation this does NOT catch (out of scope; needs probe-level coverage):
  - A `mod` arm with swapped/wrong semantics that *is* mentioned in
    the docstring. Use a translation-result probe for that class.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
CLASSIFY_CLJ = (
    REPO_ROOT
    / "scripts"
    / "elle_bridge"
    / "src"
    / "elle_bridge"
    / "classify.clj"
)


def _extract_translate_predicate_block(text: str) -> str:
    """Return the source span of the (defn translate-predicate ...) form."""
    m = re.search(r"\(defn translate-predicate\b", text)
    if not m:
        raise RuntimeError("translate-predicate defn not found")
    start = m.start()
    depth = 0
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
        i += 1
    raise RuntimeError("translate-predicate form: unbalanced parens")


def _docstring_predicate_names(block: str) -> set[str]:
    """Names appearing in the docstring's 'Supported translations:' block.

    The docstring lists each translation as `['name', ...]` on its own
    indented line. We grab the substring from 'Supported translations:'
    until the next blank-line-or-de-indent and pull out every quoted
    name in `['NAME'`.
    """
    m = re.search(
        r"Supported translations:\s*\n(?P<body>(?:.*\n)*?)\s*\"\s*\[pred-json\]",
        block,
    )
    if not m:
        # Fall back: look for lines that begin with `['NAME'`.
        body = block.split('"')[1]  # docstring is the first string literal
    else:
        body = m.group("body")
    names: set[str] = set()
    for line in body.splitlines():
        # Match ['name'  or  ['name',
        for sub in re.finditer(r"\[\s*'([A-Za-z_][A-Za-z0-9_-]*)'", line):
            names.add(sub.group(1))
    return names


def _cond_arm_predicate_names(block: str) -> set[str]:
    """Names matched by `(first pred-json)` arms inside the cond.

    Looks for both:
      (= (first pred-json) "NAME")
      (and (= (first pred-json) "NAME") ...)
    """
    names: set[str] = set()
    # `(= (first pred-json) "NAME")` — match the literal between
    # `(first pred-json)` and the next quoted string on the same or
    # following line.
    for sub in re.finditer(
        r'\(=\s+\(first\s+pred-json\)\s+"([^"]+)"', block
    ):
        names.add(sub.group(1))
    return names


def lint(path: Path = CLASSIFY_CLJ) -> tuple[bool, list[str]]:
    """Return (ok, messages). ok=True means docstring and code agree."""
    text = path.read_text()
    block = _extract_translate_predicate_block(text)
    doc_names = _docstring_predicate_names(block)
    code_names = _cond_arm_predicate_names(block)

    messages: list[str] = []
    only_in_doc = doc_names - code_names
    only_in_code = code_names - doc_names

    for name in sorted(only_in_doc):
        messages.append(
            f"DOCSTRING_LIE: predicate '{name}' is listed in "
            f"translate-predicate's 'Supported translations:' block but "
            f"has no matching cond arm in the function body."
        )
    for name in sorted(only_in_code):
        messages.append(
            f"DOC_GAP: predicate '{name}' has a cond arm in "
            f"translate-predicate but is not listed in the "
            f"'Supported translations:' docstring block."
        )

    ok = not messages
    if ok:
        messages.append(
            f"OK: translate-predicate docstring and code agree on "
            f"{sorted(doc_names) or '(no predicates)'}."
        )
    return ok, messages


def main() -> int:
    ok, messages = lint()
    for m in messages:
        print(m, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
