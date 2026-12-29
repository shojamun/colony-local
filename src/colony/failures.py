"""One name for each kind of failure, so squad leads, the resolver and the efficiency agent
count and talk about the same things."""

from __future__ import annotations

import re

_FAILED_TEST = re.compile(r"FAILED \S+::(\w+)")
_IMPORT = re.compile(r"import not allowed: ([\w.]+)")  # the sandbox's own wording
_BANNED = re.compile(r"(call|dunder attribute|dunder name) not allowed: \.?(\w+)")
# pydantic's flattened errors: "| <location> |   <message> [type=..., input_value=...]"
_LOC = re.compile(r"\|\s*([a-z_]+(?:\.[\w\[\]]+)*)\s*\|\s*(?:([^|\n]{1,160}?)\s*(?:\[type=|\||$))?")
# the message runs to pydantic's "[type=" tag: it may hold brackets itself ("uses ['3']")
_VALUE = re.compile(r"Value error, ([^|\n]{1,160}?)\s*(?:\[type=|\||$)", re.M)


def _handle_contract(t: str) -> tuple[str, str]:
    """Helper to handle contract-related failures."""
    if m := _VALUE.search(t):
        words = re.sub(r"\(?-?\d+(, ?-?\d+)?\)?|'[^']*'", "_", m.group(1)).split()
        return "contract:" + "_".join(words[:6]).lower(), m.group(1).strip()
    if m := _LOC.search(t):
        loc = re.sub(r"\.\d+", ".*", m.group(1))
        msg = re.sub(r"( after validation)?, not \d+$", "", (m.group(2) or "").strip())
        return f"contract:{loc}", f"{loc}: {msg}" if msg else f"wrong value at {loc}"
    return "contract", "the data breaks the art contract"


def classify(text: str) -> tuple[str, str]:
    """(signature, short human description) for a failure's text. Signatures are stable
    across jobs: digits and quoted values are left out of them."""
    t = text or ""
    if "token limit" in t:
        return "token_limit", "the reply hit the token limit before the code was complete"
    if m := _IMPORT.search(t):
        return (
            f"forbidden_import:{m.group(1)}",
            f"imported '{m.group(1)}', which the sandbox forbids",
        )
    if m := _BANNED.search(t):
        what = f"{m.group(1)} {m.group(2)}"
        return f"forbidden:{m.group(2)}", f"used {what}, which the sandbox forbids"
    if "timed out" in t:
        return "timeout", "ran too long"
    if "it changes nothing" in t:
        return "changes_nothing", "the draft is the same as what is in use"
    if "syntax error" in t:
        return "syntax", "the code did not parse"
    if "art contract" in t or "fits_colonys_art_contract" in t or "validation error" in t:
        return _handle_contract(t)
    if "the tests fail on your reference" in t:
        return "tests_vs_reference", "the tests disagree with the reference"
    if m := _FAILED_TEST.search(t):
        return f"test:{m.group(1)}", f"failed {m.group(1)}"
    if "lint" in t.lower() or "mypy" in t.lower():
        return "lint", "lint or type issues"
    return "other", t.strip().splitlines()[-1][:120] if t.strip() else "unknown"
