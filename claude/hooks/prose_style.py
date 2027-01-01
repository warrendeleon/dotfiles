"""Local prose style signals. This cannot detect a provider's watermark.

Scoring adapted from guillaumemeyer/watermarks-remover
skills/clean-user-facing-text/scripts/score_stylometry.py
Git blob 985bf0f950d0bf658a686555658b54a7f07cd012
Bound long matches, omit excerpts and retain only compact editorial signals.

MIT License

Copyright (c) 2026 Guillaume Meyer and contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from html.parser import HTMLParser

import prose_unicode

DEFAULT_THRESHOLD = 0.65
MIN_SAMPLE_WORDS = 30
FULL_WEIGHT_WORDS = 100

# High-frequency formulaic transition markers, hedging verbs, and structural
# boilerplate commonly overrepresented in AI-generated text across frontier LLMs.
AI_PHRASE_PATTERNS: tuple[tuple[str, str, float], ...] = (
    # (regex_pattern, human_label, weight)
    (r"\bdelve(?:s|d)?\s+into\b", "delve into", 1.2),
    (r"\ba\s+testament\s+to\b", "a testament to", 1.1),
    (r"\brich\s+tapestry(?:\s+of)?\b", "rich tapestry", 1.3),
    (r"\bplays?\s+a\s+(?:pivotal|crucial|vital|key)\s+role\b", "plays a pivotal/crucial role", 1.0),
    (
        r"\bin\s+(?:today'?s|the)\s+"
        r"(?:(?:fast-paced|ever-evolving|digital|rapidly\s+changing)\s+)*"
        r"(?:world|landscape|era|environment)\b",
        "in today's fast-paced world/landscape",
        1.4,
    ),
    (
        r"\bit\s+is\s+(?:important|essential|crucial|worth\s+noting)\s+to\s+"
        r"(?:note|remember|consider|highlight)\b",
        "it is important/crucial to note",
        0.9,
    ),
    (
        r"\bnot\s+only\b[\w\s,]{1,240}\bbut\s+(?:also\s+)?(?:serves\s+to|acts\s+as|highlights)\b",
        "not only ... but also serves to",
        0.8,
    ),
    (
        r"\bserve(?:s|d)?\s+as\s+a\s+(?:beacon|reminder|catalyst|cornerstone)\b",
        "serves as a beacon/catalyst/cornerstone",
        1.1,
    ),
    (
        r"\bunderscore(?:s|d)?\s+the\s+(?:importance|need|significance)\b",
        "underscores the importance/need",
        0.9,
    ),
    (
        r"\bfoster(?:s|ing|ed)?\s+a\s+(?:sense|culture|deeper\s+understanding)\b",
        "fosters a sense/culture",
        0.9,
    ),
    (
        r"\bseamlessly\s+(?:integrates?|integrated|blends?|combine[sd]?)\b",
        "seamlessly integrates/blends",
        1.0,
    ),
    (
        r"\bnavigat(?:e|ing|es|ed)\s+the\s+(?:complexities|intricacies|nuances)\b",
        "navigating the complexities/nuances",
        1.0,
    ),
    (r"\bmultifaceted\s+(?:nature|approach|landscape)\b", "multifaceted nature/approach", 1.0),
    (r"\bharness(?:ing|ed|es)?\s+the\s+power\s+of\b", "harnessing the power of", 1.0),
    (r"\ba\s+myriad\s+of\b", "a myriad of", 0.8),
    (r"\bparadigm\s+shift\b", "paradigm shift", 0.9),
    (r"\bholistic\s+(?:approach|view|perspective)\b", "holistic approach/perspective", 0.9),
    (r"\bin\s+conclusion\b[,\s]", "in conclusion", 0.8),
    (r"\bto\s+summarize\b[,\s]", "to summarize", 0.8),
    (r"\bultimately\b[,\s]", "ultimately,", 0.6),
    (r"\bfurthermore\b[,\s]", "furthermore,", 0.6),
    (r"\bmoreover\b[,\s]", "moreover,", 0.6),
    (r"\bas\s+an\s+ai\b", "as an AI", 1.5),
    (r"\bi\s+hope\s+this\s+helps\b", "I hope this helps", 1.2),
    # Additional patterns from the upstream scorer, based on blader/humanizer
    # and conorbronsdon/avoid-ai-writing.
    (r"\bstands?\s+as\s+a\s+testament\b", "stands as a testament to", 1.1),
    (
        r"\bmark(?:s|ing)?\s+an?\s+"
        r"(?:indelible|pivotal|significant|new)\s+(?:moment|chapter|milestone)\b",
        "marking a pivotal moment/chapter",
        1.0,
    ),
    (
        r"\b(?:reflecting|symbolizing|showcasing|underscoring)\s+(?:the|a|its)\b",
        "shallow -ing analysis (reflecting/symbolizing/showcasing)",
        0.9,
    ),
    (r"\b(?:nestled|vibrant|breathtaking)\b", "sales language (nestled/vibrant)", 0.8),
    (r"\b(?:game[- ]changer|game-changing)\b", "game-changer", 0.9),
    (r"\b(?:unparalleled|unprecedented)\b", "unparalleled/unprecedented", 0.7),
    (r"\b(?:world-class|state-of-the-art|cutting-edge)\b", "world-class/state-of-the-art", 0.8),
    (r"\b(?:revolutionary|groundbreaking)\b", "revolutionary/groundbreaking", 0.6),
    (r"\b(?:leverag(?:e|ing|ed|es)|utiliz(?:e|ing|ed|es))\b", "leverage/utilize", 0.8),
    (r"\bboasts?\b", "boasts (copula avoidance)", 0.6),
    (r"\bit['\u2019]?s\s+not\s+just\b", "it's not just X, it's Y", 0.8),
    (r"\b(?:not\s+just\b.{0,60}\bbut\s+also\b)", "not just X but also Y", 0.8),
    (r"\bdive(?:s|d)?\s+into\b", "dive into", 0.7),
    (r"\blet['\u2019]?s\s+(?:dive\s+in|get\s+started)\b", "let's dive in", 0.7),
    (r"\bin\s+order\s+to\b", "in order to", 0.6),
    (r"\bdue\s+to\s+the\s+fact\s+that\b", "due to the fact that", 0.8),
    (r"\bit(?:['\u2019]s| is)\s+worth\s+noting\s+that\b", "it is worth noting that", 0.8),
    (r"\b(?:needless\s+to\s+say|it\s+goes\s+without\s+saying)\b", "needless to say", 0.8),
    (r"\bthe\s+future\s+looks\s+bright\b", "the future looks bright", 0.9),
    (
        r"\b(?:sure\s+thing!?|great\s+question!?|happy\s+to\s+help)\b",
        "assistant chatter (sure thing/great question)",
        0.6,
    ),
)

# Candidate split gaps: whitespace after sentence punctuation, or any run
# of newlines (a paragraph break always splits). A whitespace gap after
# punctuation is kept only when what follows starts a new sentence: a plain
# `(?<=[.!?])\s+` also breaks on abbreviations ("The U.S. is"), version
# numbers ("2.0 is"), and "e.g. " fragments, inflating sentence_count and
# skewing the burstiness CV the composite score leans on.
RE_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
RE_WORDS = re.compile(r"\b[\w'-]+\b", re.UNICODE)


def _starts_sentence(ch: str) -> bool:
    """True when *ch* may begin a new sentence.

    `str.isupper()` is Unicode-aware, so non-English prose splits at its
    sentence starts too (the skill supports non-English text): an ASCII
    `[A-Z]` class rejected characters like "É", "П", and "Ω" and fused the
    sentences they began into one, skewing the burstiness CV.
    """
    return ch.isupper() or "0" <= ch <= "9" or ch in "\"'(["



def extract_sentences(text: str) -> list[str]:
    """Split text into sentences while ignoring blank lines and code block markers."""
    clean_lines = []
    in_code_block = False
    for line in text.splitlines():
        trimmed = line.strip()
        if trimmed.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block or not trimmed:
            continue
        clean_lines.append(trimmed)

    raw_text = "\n".join(clean_lines)
    if not raw_text.strip():
        return []

    chunks = []
    last = 0
    for m in RE_SENTENCE_SPLIT.finditer(raw_text):
        gap = m.group(0)
        nxt = raw_text[m.end() : m.end() + 1]
        # Paragraph breaks always split; a punctuation gap only when the
        # next character starts a new sentence. "e.g." and "i.e." end in a
        # period, so the capital they often introduce ("e.g. London") is a
        # proper noun, not a new sentence.
        prev = raw_text[max(0, m.start() - 4) : m.start()].lower()
        if "\n" in gap or (_starts_sentence(nxt) and not prev.endswith(("e.g.", "i.e."))):
            chunks.append(raw_text[last : m.start()])
            last = m.end()
    chunks.append(raw_text[last:])
    sentences = [s.strip() for s in chunks if s.strip()]
    return sentences


def extract_words(text: str) -> list[str]:
    """Extract normalized alphanumeric word tokens."""
    return [w.lower() for w in RE_WORDS.findall(text)]


def compute_burstiness(sentences: list[str]) -> tuple[float, float, float | None]:
    """Compute mean sentence word length, standard deviation, and coefficient of variation (CV).

    CV is ``None`` when it cannot be measured (no sentences, or fewer than two
    with words): a one-or-zero-sample CV is undefined, and reporting it as 0.0
    made the caller's tiering read "perfectly uniform" — the strongest
    LLM-likeness signal — for text whose body yielded no sentences at all (#132).
    """
    if not sentences:
        return 0.0, 0.0, None

    lengths = [len(extract_words(s)) for s in sentences]
    lengths = [L for L in lengths if L > 0]
    if len(lengths) < 2:
        mean_len = float(lengths[0]) if lengths else 0.0
        return mean_len, 0.0, None

    mean_len = sum(lengths) / len(lengths)
    variance = sum((x - mean_len) ** 2 for x in lengths) / (len(lengths) - 1)
    std_dev = math.sqrt(variance)
    cv = (std_dev / mean_len) if mean_len > 0 else 0.0
    return mean_len, std_dev, cv


def compute_mattr(words: list[str], window_size: int = 50) -> float:
    """Compute Moving-Average Type-Token Ratio (MATTR) across sliding windows."""
    n = len(words)
    if n == 0:
        return 0.0
    if n <= window_size:
        return len(set(words)) / n

    total_ttr = 0.0
    num_windows = n - window_size + 1
    # Sliding window counts
    current_window = Counter(words[:window_size])
    total_ttr += len(current_window) / window_size

    for i in range(1, num_windows):
        leaving_word = words[i - 1]
        entering_word = words[i + window_size - 1]

        current_window[leaving_word] -= 1
        if current_window[leaving_word] == 0:
            del current_window[leaving_word]

        current_window[entering_word] += 1
        total_ttr += len(current_window) / window_size

    return total_ttr / num_windows


def classify_density(score: float | None) -> str:
    """Map a composite score to an edit-decision tier.

    ``high`` means the text sits at or above the suspicious threshold, so the
    skill's rewrite pass should engage; ``medium``/``low`` mean the measurable
    AI-density signals are weaker and the skill should mainly verify rather than
    rewrite. ``uncalibrated`` is returned for samples too short to score.
    """
    if score is None:
        return "uncalibrated"
    if score >= DEFAULT_THRESHOLD:
        return "high"
    if score >= 0.40:
        return "medium"
    return "low"



class PageCopy(HTMLParser):
    skip = {'script', 'style', 'pre', 'code', 'kbd', 'svg', 'math', 'template', 'samp', 'blockquote', 'q'}

    def __init__(self):
        super().__init__()
        self.parts = []
        self.inside = []

    def handle_starttag(self, tag, attrs):
        if tag in self.skip:
            self.inside.append(tag)
        if not self.inside:
            for key, value in attrs:
                if key in ('alt', 'title', 'placeholder', 'aria-label', 'aria-description') and value:
                    self.parts.append(value)
            if tag == 'meta' and dict(attrs).get('name') == 'description':
                self.parts.append(dict(attrs).get('content') or '')

    def handle_endtag(self, tag):
        if self.inside and self.inside[-1] == tag:
            self.inside.pop()

    def handle_data(self, data):
        if not self.inside and data.strip():
            self.parts.append(data.strip())


def page_copy(text):
    parser = PageCopy()
    parser.feed(text)
    parser.close()
    return visible(' '.join(parser.parts))


def visible(masked):
    """Use the same exclusions as the character check for original source material."""
    text = re.sub(r"\x00+", " ", masked)
    text = re.sub(r"\n(?:[ \t]*\n)+", "\n", text)
    return prose_unicode._KEEP.sub(" ", text)


def measure(text):
    words = extract_words(text)
    word_count = len(words)
    metrics = dict(words=word_count, tier="uncalibrated", score=None, watermark="unverified")
    if word_count < MIN_SAMPLE_WORDS:
        return metrics
    _, _, cv = compute_burstiness(extract_sentences(text))
    mattr = compute_mattr(words)
    matches = Counter()
    for pattern, label, weight in AI_PHRASE_PATTERNS:
        count = sum(1 for _ in re.finditer(pattern, text, re.IGNORECASE))
        if count:
            matches[label] += count * weight
    ngram_density = sum(matches.values()) / (word_count / 100.0)

    # 3. Component Sub-scores (0.0 to 1.0)
    burstiness_score: float | None
    if cv is None:
        # Fewer than two parseable sentences: burstiness is unmeasurable, not
        # maximally LLM-like. The composite renormalizes over the remaining
        # components instead of crediting the strongest signal (#132).
        burstiness_score = None
    elif cv < 0.25:
        burstiness_score = 0.95
    elif cv < 0.35:
        burstiness_score = 0.80
    elif cv < 0.45:
        burstiness_score = 0.50
    elif cv < 0.55:
        burstiness_score = 0.25
    else:
        burstiness_score = 0.05

    # N-gram subscore: >1.5 weighted matches per 100 words is very high
    if ngram_density >= 2.0:
        ngram_score = 1.0
    elif ngram_density >= 1.0:
        ngram_score = 0.75
    elif ngram_density >= 0.5:
        ngram_score = 0.45
    elif ngram_density > 0:
        ngram_score = 0.20
    else:
        ngram_score = 0.0

    diversity_score = 0.4 if 0.68 <= mattr <= 0.76 else 0.1

    # 4. Composite Scoring & Small-Sample Dampening
    if burstiness_score is None:
        raw_composite = ((ngram_score * 0.45) + (diversity_score * 0.10)) / 0.55
    else:
        raw_composite = (burstiness_score * 0.45) + (ngram_score * 0.45) + (diversity_score * 0.10)

    # Dampening factor: scales smoothly from 0.4 at MIN_SAMPLE_WORDS up to 1.0 at FULL_WEIGHT_WORDS
    if word_count < FULL_WEIGHT_WORDS:
        dampener = 0.4 + 0.6 * (
            (word_count - MIN_SAMPLE_WORDS) / (FULL_WEIGHT_WORDS - MIN_SAMPLE_WORDS)
        )
    else:
        dampener = 1.0

    final_score = min(1.0, max(0.0, raw_composite * dampener))

    metrics.update(tier=classify_density(final_score), score=round(final_score, 4))
    if matches:
        metrics["patterns"] = [label for label, _ in matches.most_common(3)]
    return metrics
