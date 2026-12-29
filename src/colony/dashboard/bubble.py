"""Speech-bubble word wrap. The agents failed this job (8b kept importing textwrap, which the
sandbox forbids; 14b put every word on its own line), so the system tier wrote it."""

from __future__ import annotations


def wrap(text: str, width: int, max_lines: int) -> list[str]:
    words: list[str] = []
    for word in text.split():
        while len(word) > width:
            words.append(word[:width])
            word = word[width:]
        if word:
            words.append(word)
    lines: list[str] = []
    for word in words:
        if lines and len(lines[-1]) + 1 + len(word) <= width:
            lines[-1] += " " + word
        else:
            lines.append(word)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][: max(0, width - 3)].rstrip() + "..."
    return lines
