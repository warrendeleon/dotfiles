"""Character checks for reader-facing prose. No file writes or network calls.

Tables and contextual checks adapted from guillaumemeyer/watermarks-remover
skills/clean-user-facing-text/scripts/text_unicode.py
Git blob e1b406bdc544407afdf27c3034d5fea44e88b194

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

import re
import unicodedata

# Format / invisible controls commonly used for steganography or broken pastes.
STRIP_CODEPOINTS: frozenset[int] = frozenset(
    {
        0x00AD,  # soft hyphen
        0x034F,  # combining grapheme joiner
        0x061C,  # Arabic letter mark
        0x115F,  # Hangul choseong filler
        0x1160,  # Hangul jungseong filler
        0x17B4,  # Khmer vowel inherent AQ
        0x17B5,  # Khmer vowel inherent AA
        0x180B,  # Mongolian free variation selector-1
        0x180C,
        0x180D,
        0x180E,  # Mongolian vowel separator
        0x180F,  # Mongolian free variation selector-4 (Unicode 14)
        0x200B,  # zero width space
        0x200C,  # zero width non-joiner
        0x200D,  # zero width joiner
        0x200E,  # LRM
        0x200F,  # RLM
        0x202A,  # LRE
        0x202B,  # RLE
        0x202C,  # PDF
        0x202D,  # LRO
        0x202E,  # RLO
        0x2060,  # word joiner
        0x2061,  # function application
        0x2062,  # invisible times
        0x2063,  # invisible separator
        0x2064,  # invisible plus
        0x2066,  # LRI
        0x2067,  # RLI
        0x2068,  # FSI
        0x2069,  # PDI
        0x206A,  # inhibit symmetric swapping
        0x206B,
        0x206C,
        0x206D,
        0x206E,
        0x206F,
        0xFEFF,  # BOM / ZWNBSP
        0xFE00,  # variation selectors
        0xFE01,
        0xFE02,
        0xFE03,
        0xFE04,
        0xFE05,
        0xFE06,
        0xFE07,
        0xFE08,
        0xFE09,
        0xFE0A,
        0xFE0B,
        0xFE0C,
        0xFE0D,
        0xFE0E,
        0xFE0F,
        0x3164,  # Hangul filler (blank compatibility jamo)
        0xFFA0,  # halfwidth Hangul filler
        0xFFF9,  # interlinear annotation
        0xFFFA,
        0xFFFB,
    }
)

# Spaces that look like (or substitute for) U+0020.
SPACE_HOMOGLYPHS: dict[int, str] = {
    0x00A0: " ",  # no-break space
    0x1680: " ",  # Ogham space mark
    0x2000: " ",  # en quad
    0x2001: " ",  # em quad
    0x2002: " ",  # en space
    0x2003: " ",  # em space
    0x2004: " ",  # three-per-em space
    0x2005: " ",  # four-per-em space
    0x2006: " ",  # six-per-em space
    0x2007: " ",  # figure space
    0x2008: " ",  # punctuation space
    0x2009: " ",  # thin space
    0x200A: " ",  # hair space
    0x202F: " ",  # narrow no-break space
    0x205F: " ",  # medium mathematical space
    0x3000: " ",  # ideographic space
}

# Variation selectors beyond FE0x (VS17-VS256 in Supplementary Special-purpose)
_VS_SUPPLEMENT = range(0xE0100, 0xE01F0)

_RESERVED_IGNORABLE_CPS: frozenset[int] = frozenset({0x2065, 0xE0000})
_RESERVED_IGNORABLE_RANGES: tuple[range, ...] = (
    range(0xFFF0, 0xFFF9),
    range(0xE0080, 0xE0100),
    range(0xE01F0, 0xE1000),
)


def _is_reserved_ignorable(cp: int) -> bool:
    if cp in _RESERVED_IGNORABLE_CPS:
        return True
    return any(cp in r for r in _RESERVED_IGNORABLE_RANGES)

def _is_noncharacter(cp: int) -> bool:
    return 0xFDD0 <= cp <= 0xFDEF or (cp & 0xFFFE) == 0xFFFE

_PRESERVABLE_BIDI_CPS: frozenset[int] = frozenset(
    {
        0x061C,
        0x200E,
        0x200F,
        0x2066,
        0x2067,
        0x2068,
        0x2069,
    }
)

def _is_emoji_base(cp: int) -> bool:
    """Return True for characters that can start or continue an emoji sequence."""
    if 0x1F000 <= cp <= 0x1FAFF:
        return True
    if 0x2190 <= cp <= 0x25FF:  # arrows, technical symbols, enclosed symbols
        return True
    if 0x2600 <= cp <= 0x27BF:  # misc symbols / dingbats / arrows
        return True
    if 0x2B00 <= cp <= 0x2BFF:  # misc symbols and arrows
        return True
    # Emoji=Yes singletons outside the ranges above (general punctuation,
    # letterlike symbols, supplemental arrows-B): !!, !?, i, curved up/down
    # arrows. Without these a VS16 after them is stripped, visibly turning
    # the emoji presentation back into the text glyph.
    if cp in (0x203C, 0x2049, 0x2139, 0x2934, 0x2935):
        return True
    if cp in (0x00A9, 0x00AE, 0x2122, 0x3030, 0x303D, 0x3297, 0x3299):
        return True
    # keycap bases
    return cp in (0x0023, 0x002A) or 0x0030 <= cp <= 0x0039

_SCRIPT_JOINERS: frozenset[int] = frozenset({0x200C, 0x200D})
_TAG_RANGE = range(0xE0020, 0xE0080)

def _joining_script(cp: int) -> str | None:
    """Return a broad script group where ZWJ/ZWNJ can be orthographic."""
    for start, end, name in (
        (0x0600, 0x08FF, "arabic"),
        (0x0900, 0x0DFF, "indic"),
        (0x0F00, 0x109F, "south-asian"),
        (0x1780, 0x17FF, "khmer"),
        (0x1800, 0x18AF, "mongolian"),
    ):
        if start <= cp <= end and unicodedata.category(chr(cp))[0] in ("L", "M"):
            return name
    return None


def _is_cjk_ideograph(cp: int) -> bool:
    return (
        0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0xF900 <= cp <= 0xFAFF
        or 0x20000 <= cp <= 0x323AF
    )

def _valid_flag_tag_indices(text: str) -> set[int]:
    """Indices in complete subdivision-flag tag sequences."""
    valid: set[int] = set()
    i = 0
    while i < len(text):
        if ord(text[i]) != 0x1F3F4:  # waving black flag
            i += 1
            continue
        j = i + 1
        while j < len(text) and 0xE0020 <= ord(text[j]) <= 0xE007E:
            j += 1
        if j > i + 1 and j < len(text) and ord(text[j]) == 0xE007F:
            valid.update(range(i + 1, j + 1))
            i = j + 1
        else:
            i += 1
    return valid

def _valid_bidi_embedding_indices(text: str) -> set[int]:
    """Indices belonging to complete LRE/RLE ... PDF pairs, excluding overrides."""
    valid: set[int] = set()
    stack: list[tuple[int, int]] = []
    for index, char in enumerate(text):
        cp = ord(char)
        if cp in (0x202A, 0x202B, 0x202D, 0x202E):
            stack.append((cp, index))
        elif cp == 0x202C:
            if not stack:
                continue
            opener, opener_index = stack.pop()
            if opener in (0x202A, 0x202B):
                valid.update((opener_index, index))
    return valid


# Outside Latin prose a space, selector or joiner may affect shaping or line breaks.
# Leave script-specific controls alone. Preserve private-use glyphs and maths.
_CONTROLS = (STRIP_CODEPOINTS - _PRESERVABLE_BIDI_CPS
             - {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x3164, 0xFFA0}
             - set(range(0x180B, 0x1810)) - set(range(0x2061, 0x2065)))
_SPACES = SPACE_HOMOGLYPHS.keys() - {0x1680, 0x3000}
_SUSPECT = re.compile("[" + "".join(map(chr, sorted(_CONTROLS | _SPACES))) +
                      r"\u2065\ufff0-\ufff8\ufdd0-\ufdef\U000e0000-\U000e0fff" +
                      "".join(chr((plane << 16) | end) for plane in range(17)
                              for end in (0xfffe, 0xffff)) + "]")
# These are original quotations, identifiers or destinations, not generated prose.
_KEEP = re.compile(
    r"(?m)^[ \t]*>[^\n]*|^ {4}[^\n]*|^\s*\[[^\]\n]+\]:[^\n]*"
    r"|“[^”\n]*”|‘[^’\n]*’|«[^»\n]*»|\"[^\"\n]*\""
    r"|<(?P<tag>pre|code|kbd|samp|script|style|math|svg|blockquote|q)\b[^>]*>[\s\S]*?</(?P=tag)\s*>"
    r"|</?[a-z][^<>\n]*>|(?:https?://|mailto:|www\.)[^\s<>]+"
    r"|\$\$[\s\S]*?\$\$|\$[^$\n]+\$|(?:^|\s)(?:\.\.?/|~/|/)[^\s]+"
    r"|\{(?P<jira>code|noformat|quote)(?::[^}\n]*)?\}[\s\S]*?\{(?P=jira)\}|\{\{[^}\n]*\}\}",
    re.I,
)


def suspicious(text):
    return _SUSPECT.search(text) is not None


def _latin(ch):
    return ch.isalpha() and unicodedata.name(ch, "").startswith("LATIN ")


def _replacement(text, i, flags, embeddings):
    cp = ord(text[i])
    left = text[i-1] if i else "\n"
    right = text[i+1] if i+1 < len(text) else "\n"
    a, b = ord(left), ord(right)
    if i in flags or i in embeddings:
        return None
    if cp in _TAG_RANGE or _is_noncharacter(cp) or _is_reserved_ignorable(cp) or 0xE0001 <= cp < 0xE0020:
        return ""
    if cp in _SPACES:
        # Keep units, number grouping, French punctuation and intentional typography.
        return " " if _latin(left) and _latin(right) else None
    if cp in _VS_SUPPLEMENT or 0xFE00 <= cp <= 0xFE0F:
        if _is_cjk_ideograph(a) or _is_emoji_base(a) or (left.isalpha() and not _latin(left)):
            return None
    if cp in _SCRIPT_JOINERS:
        if _joining_script(a) or _joining_script(b):
            return None
        if cp == 0x200D and (_is_emoji_base(a) or a == 0xFE0F) and _is_emoji_base(b):
            return None
    if cp in {0x200B, 0x200C, 0x200D, 0x2060, 0x00AD}:
        if any(c.isalpha() and not _latin(c) for c in (left, right)):
            return None
    return ""


def changes(text, masked=None, *, source=False):
    """Yield (offset, replacement) in the original text. Source results are advisory only."""
    if not suspicious(text):
        return
    view = text if masked is None else masked
    flags = _valid_flag_tag_indices(text) if "\U0001f3f4" in text else set()
    embeddings = _valid_bidi_embedding_indices(text) if "\u202c" in text else set()
    protected = iter(()) if source else _KEEP.finditer(view)
    span = next(protected, None)
    for match in _SUSPECT.finditer(view):
        i = match.start()
        while span and span.end() <= i:
            span = next(protected, None)
        if span and span.start() <= i:
            continue
        if i == 0 and text.startswith("\ufeff"):
            continue  # possible file encoding marker
        value = _replacement(text, i, flags, embeddings)
        if value is not None:
            yield i, value


def lint_hits(doc):
    for i, replacement in changes(doc.text, doc.masked):
        yield dict(line=doc.line_of(i), start=i, text="U+%04X" % ord(doc.text[i]),
                   kind="unicode", table="Hidden characters", tag="house", also=[],
                   replacement="ordinary space" if replacement else "remove stray character",
                   region="prose")
