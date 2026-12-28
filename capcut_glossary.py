"""Fix words that speech recognition keeps getting wrong (brand names, English terms in Vietnamese speech):
{"heard": "right"}, e.g. {"cấp kết": "CapCut"}. Whole words only, upper / lower case ignored, accents matter.
Words with a time each keep it: a replacement with another number of words shares the time of the words it replaces."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from typing import Any

import capcut_writer as cw

_EDGE = re.compile(r"^(\W*)(.*?)(\W*)$", re.S)  # punctuation before, the word, punctuation after


def _core(word: str) -> str:
    return unicodedata.normalize("NFC", _EDGE.match(word)[2]).casefold()


class Glossary:
    """Replaces and counts. Make one per tool call, so that the counts are that call's."""

    def __init__(self, terms: dict[str, str] | None):
        rules = []
        for heard, right in (terms or {}).items():
            words = [_core(w) for w in str(heard).split()]
            if not words or not all(words) or not str(right or "").strip():
                raise cw.WriteError('glossary is {"heard": "right"}, with words on both sides, e.g. '
                                    '{"cấp kết": "CapCut"}.')
            rules.append((words, str(right).split(), str(heard)))
        self.rules = sorted(rules, key=lambda r: -len(r[0]))  # the longest match wins
        self.counts: dict[str, int] = {}

    def _runs(self, words: list[str]) -> Iterator[tuple[int, int, list[str] | None]]:
        """(first word, how many, the words to put there or None to leave them), from left to right."""
        cores = [_core(w) for w in words]
        i = 0
        while i < len(words):
            for heard, right, name in self.rules:
                n = len(heard)
                # punctuation inside means two separate phrases
                if cores[i:i + n] == heard and not any(_EDGE.match(w)[3] for w in words[i:i + n - 1]):
                    before, first, _ = _EDGE.match(words[i]).groups()
                    new = list(right)
                    if first[:1].isupper() and " ".join(new).islower():  # it began a sentence
                        new[0] = new[0][:1].upper() + new[0][1:]
                    new[0], new[-1] = before + new[0], new[-1] + _EDGE.match(words[i + n - 1])[3]
                    self.counts[name] = self.counts.get(name, 0) + 1
                    yield i, n, new
                    i += n
                    break
            else:
                yield i, 1, None
                i += 1

    def words(self, words: list[dict[str, Any]], text: str = "word", start: str = "start",
              end: str = "end") -> list[dict[str, Any]]:
        """Timed words, corrected. text / start / end: the names of their fields."""
        out = []
        for i, n, new in self._runs([w[text] for w in words]):
            old = words[i:i + n]
            if new is None:
                out += old
            elif len(new) == n:
                out += [{**w, text: t} for w, t in zip(old, new)]
            else:
                a, length, size = old[0][start], old[-1][end] - old[0][start], sum(map(len, new))
                at = 0
                for t in new:
                    row = {**old[0], text: t, start: round(a + length * at / size, 3)}
                    at += len(t)
                    out.append({**row, end: round(a + length * at / size, 3)})
        return out

    def text(self, text: str) -> str:
        """Plain text, corrected; spaces and line breaks around the replaced words stay."""
        parts = re.split(r"(\s+)", text)
        words, gaps = parts[::2], [*parts[1::2], ""]
        return "".join((words[i] if new is None else " ".join(new)) + gaps[i + n - 1] for i, n, new in self._runs(words))

    def cues(self, cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Subtitle cues of capcut_writer.parse_subtitles, corrected."""
        out = []
        for c in cues:
            if c.get("words"):
                ws = self.words(c["words"])
                out.append({**c, "words": ws, "text": " ".join(w["word"] for w in ws)})
            else:
                out.append({**c, "text": self.text(c["text"])})
        return out

    def report(self) -> dict[str, Any]:
        """For a tool's answer: what was replaced and how often, and what was not heard."""
        if not self.rules:
            return {}
        return {"glossary": {"replaced": [{"heard": h, "right": " ".join(r), "times": self.counts[h]}
                                          for _, r, h in self.rules if h in self.counts],
                             "not_heard": [h for _, _, h in self.rules if h not in self.counts]}}
