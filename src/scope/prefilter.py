"""Rank files against the task text with a small BM25-style search. No API cost.

The walker already holds every file in memory, so searching in process avoids requiring
ripgrep and lets rare words count for more than common ones.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass

from .repomap import SourceFile

# Words that describe the request rather than the code.
STOPWORDS = set(
    """
    a about above add added adding after again all also always am an and any anything are as at
    be because been before being below between both bug bugs but by can cannot cause causes
    change changes code correct correctly could currently did do does doesn doing don done each
    error errors even every expected fail failed failing fails feature few file files fix fixed
    fixes fixing for from get gets getting give given gives go goes had handle has have having
    here how however i if implement improve in incorrect incorrectly instead into is isn issue
    it its just let like ll look make makes making many may me might more most much must my need
    needs never new no not now of off on once one only or other our out over please possible
    problem properly re really refactor remove result results return returns right run running
    same see set should show since so some something still such support sure than that the their
    them then there these they thing this those through to too try trying under unexpected until
    up update us use used user users uses using ve very want was way we well were what when where
    whether which while who why will with without won work working works would wrong yet you
    your
    """.split()  # noqa: SIM905
)

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_IDENTIFIER = re.compile(r"[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*)*")
_SUBWORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_SUFFIX = re.compile(r"(ations?|ations|ing|ers?|ies|ed|es|e|s|y)$")

K1, B = 1.2, 0.6  # term saturation and length normalisation
PATH_BOOST, OUTLINE_BOOST = 2.0, 1.0  # a hit in the name or a signature beats one in the body
MAX_HITS = 25  # BM25 has saturated long before this, so stop counting
TASK_END = 4_000  # characters read from each end of a very long task


@dataclass
class Match:
    path: str
    score: float
    terms: dict[str, int]  # term -> hits in the body, for display to the selector


def extract_terms(task: str) -> dict[str, float]:
    """Map search terms to weights: exact identifiers first, then stemmed plain words."""
    if len(task) > 2 * TASK_END:
        # A pasted log: the request and the final error sit at its ends. Every extra term
        # means another scan of the whole repo.
        task = f"{task[:TASK_END]}\n{task[-TASK_END:]}"
    terms: dict[str, float] = {}
    for ident in _IDENTIFIER.findall(task):
        # snake_case, camelCase, kebab-case and dotted names are almost always real symbols.
        if re.search(r"[a-z][A-Z]|\w[_.-]\w", ident) and len(ident) > 3:
            terms[ident.lower()] = 2.5
    for word in _WORD.findall(task):
        for part in {word, *_SUBWORD.findall(word)}:
            low = part.lower()
            if len(low) > 1 and low not in terms and low not in STOPWORDS and not low.isdigit():
                terms.setdefault(_stem(low), 1.0)
                if len(low) == 4:  # `cors` is not a plural, so keep it next to `cor`
                    terms.setdefault(low, 1.0)
    return terms


def rank(files: dict[str, SourceFile], task: str) -> list[Match]:
    """Files that match the task at all, best first."""
    terms = extract_terms(task)
    hits: dict[str, Counter] = {}
    in_name: dict[str, set[str]] = {}
    found_in: Counter = Counter()  # term -> number of files, for rarity

    for path, file in files.items():
        lowered = file.text.lower()
        counts: Counter = Counter()
        for term in terms:
            if n := count_hits(term, file.text, lowered):
                counts[term] = n
            if count_hits(term, path, path.lower()):
                in_name.setdefault(path, set()).add(term)
        if counts or path in in_name:
            hits[path] = counts
            found_in.update(counts.keys() | in_name.get(path, set()))

    if not hits:
        return []
    average = sum(len(f.text) for f in files.values()) / len(files) or 1
    matches = []
    for path, counts in hits.items():
        file, name_terms = files[path], in_name.get(path, set())
        signatures = "\n".join(file.outline)
        low_signatures = signatures.lower()
        length = 1 - B + B * len(file.text) / average
        score = 0.0
        for term in counts.keys() | name_terms:
            n = counts[term]
            rarity = math.log(1 + (len(files) - found_in[term] + 0.5) / (found_in[term] + 0.5))
            weight = n * (K1 + 1) / (n + K1 * length) if n else 0.0
            weight += PATH_BOOST * (term in name_terms)
            weight += OUTLINE_BOOST * bool(n and count_hits(term, signatures, low_signatures))
            score += terms[term] * rarity * weight
        matches.append(Match(path, score, dict(counts.most_common(6))))
    return sorted(matches, key=lambda m: (-m.score, m.path))


def _stem(word: str) -> str:
    """Trim common endings so `pagination` finds `paginate`, but keep at least four letters."""
    stem = _SUFFIX.sub("", word)
    if len(stem) >= 4:
        return stem
    # Short words only lose a plural: `roles` finds `role`, `jobs` finds `job`.
    return word[:-1] if len(word) > 3 and re.search(r"[^s]s$", word) else word


def count_hits(term: str, text: str, lowered: str) -> int:
    """Count subword hits: `rate` in `rate_limit` and `RateLimiter`, not in `generate`."""
    if len(text) != len(lowered):  # a few Unicode letters change length when lowered
        text = lowered
    hits, at = 0, lowered.find(term)
    while at != -1 and hits < MAX_HITS:
        before = text[at - 1] if at else " "
        # A subword starts after a non-letter, or at a capital: `Parser` in `HtmlParser` and,
        # because a lowercase letter comes next, in `XMLParser`.
        hits += not before.isalpha() or (
            text[at].isupper() and (before.islower() or text[at + 1 : at + 2].islower())
        )
        at = lowered.find(term, at + len(term))
    return hits
