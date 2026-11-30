"""Sizes written different ways, read as one size.

Marketplaces spell the same size differently: Depop offers XXL, eBay offers
2XL, and a plus tag reads 2X. ``size_key`` gives all of them one spelling, so a
size can be compared, and ``size_choice`` finds it among a marketplace's own choices.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any


def canonical_size(size: Any) -> str:
    """Shorten spelled-out US letter sizes (``XLARGE`` -> ``XL``, ``XXLARGE`` -> ``XXL``).

    Leaves ranges (``XL (18/20)``), numeric/waist/shoe sizes (``34x32``, ``10.5``, ``0``),
    petite/tall codes (``PS``, ``XLT``), and ``One Size`` unchanged.
    """
    text = "" if size is None else str(size).strip()
    if not text or "(" in text:
        return text
    compact = re.sub(r"[\s.\-]+", "", text.upper())
    short = _abbreviate_words(compact)
    if short != compact:
        return short
    if _REPEATED_SIZE.fullmatch(compact) or _COUNTED_SIZE.fullmatch(compact) or compact == "M":
        return compact
    return text


def size_key(size: Any) -> str:
    """A size as one spelling, so a tag reading ``Large (12/14)`` or ``2X`` matches ``L`` or ``2XL``."""
    text = _abbreviate_words(re.sub(r"[\s.\-]+", "", _TAG_RANGE.sub("", str(size or "")).upper()))
    if counted := _COUNTED_SIZE.match(text):
        return f"{counted.group(1)}X{counted.group(2) or 'L'}"
    if repeated := _REPEATED_SIZE.match(text):
        xs, letter = len(repeated.group(1)), repeated.group(2)
        return f"{xs}X{letter}" if xs > 1 else "X" * xs + letter
    return text


def letter_size(size: Any) -> str | None:
    """The size in counted letters (``2XL``, ``XS``, ``M``) when it is a plain letter size, else None.

    A size with a range, like a kids ``XL (18/20)``, is a different choice from ``XL`` and is left alone.
    """
    if "(" in str(size or ""):
        return None
    key = size_key(size)
    return key if _LETTER_SIZE.fullmatch(key) else None


def size_choice(size: Any, choices: Iterable[Any]) -> str | None:
    """The one choice that is ``size`` as the marketplace spells it, or None.

    Tried in order, each only when the earlier ones find nothing: the same
    text; the same text ignoring case, spaces, dots and dashes (``one-size``);
    One Size under any of its names (``OS``); the same letter size
    (``XXL`` is ``2XL``), reading a kids ``XL (18/20)`` as ``XL`` only when the
    choices do not offer the range itself; and the same measurement, which is
    Depop's ``36"`` for a tag that reads 36. A step that matches more than one
    choice is ambiguous and matches none.
    """
    text = str(size or "").strip()
    labels = [str(choice) for choice in choices if str(choice or "").strip()]
    if not text or not labels:
        return None
    if text in labels:
        return text
    steps = ((_squashed, _squashed), (_one_size, _one_size), (letter_size, letter_size),
             (_letters_without_range, letter_size), (_measured, _measured))
    for read_size, read_choice in steps:
        wanted = read_size(text)
        if not wanted:
            continue
        found = [label for label in labels if read_choice(label) == wanted]
        if found:
            return found[0] if len(found) == 1 else None
    return None


def title_names_size(title: Any, size: Any) -> bool:
    """Whether ``title`` already names ``size`` somewhere, as written or another way.

    ``Men's L``, ``Large`` and ``2X`` name L and 2XL; ``11/30`` is a more
    specific 11, and ``(6-7)`` names 6-7. A waist-by-inseam ``34x32`` does not
    name 34: a men's bottoms size is the waist alone.
    """
    words = [word.strip(",.;:!()[]") for word in str(title or "").split()]
    words = [word.casefold() for word in words if word]
    wanted = [part.casefold() for part in (part.strip("()") for part in str(size or "").split()) if part]
    if not words or not wanted:
        return False
    if len(wanted) == 1 and re.fullmatch(r"\d{1,2}(?:\.5)?", wanted[0]):
        # A bare number is a size only beside a size word (Size 11, W 32) or as
        # 11/30, never Jordan 11 or 3/4 Sleeve.
        number = wanted[0]
        return any(
            (word == number and index and words[index - 1].replace("\u2019", "'") in _SIZE_LEAD_WORDS)
            or (word.startswith(number + "/") and word[len(number) + 1:] not in _FRACTION_DENOMINATORS)
            for index, word in enumerate(words)
        )
    if any(words[i:i + len(wanted)] == wanted for i in range(len(words) - len(wanted) + 1)):
        return True
    key = size_key(size)
    if not key:
        return False
    pairs = (a + b for a, b in zip(words, words[1:], strict=False))
    return any(size_key(word) == key for word in (*words, *pairs))


def _abbreviate_words(compact: str) -> str:
    compact = _SIZE_WORDS.get(compact, compact)
    compact = _EXTRA_WORD.sub(lambda match: "X" * (len(match.group(1)) // 5) + match.group(2)[0], compact)
    return _X_WORD.sub(lambda match: match.group(1) + match.group(2)[0], compact)


def _squashed(text: str) -> str:
    return re.sub(r"[\s.\-]+", "", text).casefold()


def _one_size(text: str) -> str | None:
    return "one size" if _squashed(text) in {"os", "onesize", "onesizefitsall", "osfa"} else None


def _letters_without_range(text: str) -> str | None:
    return letter_size(_TAG_RANGE.sub("", text))


def _measured(text: str) -> str | None:
    """One measurement, with or without its label and unit: 36, 36", Waist 36 in."""
    value = _MEASUREMENT_LABEL.sub("", str(text or "").strip())
    value = _MEASUREMENT_UNIT.sub("", value).strip()
    return value if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value) else None


# Words that make the number after them a size: Size 11, W 32, Men's 10.
_SIZE_LEAD_WORDS = frozenset({
    "size", "sz", "us", "uk", "eu", "w", "waist", "men's", "mens", "women's", "womens",
    "youth", "kids", "kid's", "girls", "girl's", "boys", "boy's", "juniors", "junior's", "toddler",
})
# 3/4 Sleeve and 1/2 Zip are fractions, not a size and its inseam or range.
_FRACTION_DENOMINATORS = frozenset({"", "2", "3", "4", "8"})
# A measurement's label and unit are how a marketplace writes the size, not a
# different size: Depop's men's 36" is the 36 a tag reads.
_MEASUREMENT_LABEL = re.compile(r"^(?:WAIST|NECK|CHEST|INSEAM|LENGTH|US)\s+", re.IGNORECASE)
_MEASUREMENT_UNIT = re.compile(r'\s*(?:IN\.?|["”″])$', re.IGNORECASE)
# The range a tag gives after the size, like ``M (8-10)``, is not the size.
_TAG_RANGE = re.compile(r"(?<=\S)\s*\([^)]*\)\s*$")
_SIZE_WORDS = {
    "EXTRASMALL": "XS", "XSMALL": "XS", "SMALL": "S", "MEDIUM": "M", "LARGE": "L",
    "EXTRALARGE": "XL", "XLARGE": "XL", "XXLARGE": "XXL", "XXXLARGE": "XXXL",
}
# Extra Extra Large and Extra Extra Small, as XXL and XXS.
_EXTRA_WORD = re.compile(r"^((?:EXTRA){1,4})(LARGE|SMALL)$")
# 3X-Large and XX-Small, as 3XL and XXS.
_X_WORD = re.compile(r"^([2-9]?X+)(LARGE|SMALL)$")
# 2XL, 3XS, and plus sizing's 2X, which is 2XL.
_COUNTED_SIZE = re.compile(r"^([2-9])X([SL]?)$")
# XS, XXL, XXXL.
_REPEATED_SIZE = re.compile(r"^(X*)([SL])$")
_LETTER_SIZE = re.compile(r"[2-9]X[SL]|X?[SL]|M")
