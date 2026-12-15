"""Sizes written different ways, read as one size.

Marketplaces spell the same size differently: Depop offers XXL, eBay offers
2XL, and a plus tag reads 2X. ``size_key`` gives all of them one spelling, so a
size can be compared, and ``size_choice`` finds it among a marketplace's own choices.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any


def canonical_size(size: Any) -> str:
    """Shorten spelled-out US letter sizes (``XLARGE`` -> ``XL``, ``XXLARGE`` -> ``XXL``).

    Leaves ranges (``XL (18/20)``), numeric/waist/shoe sizes (``34x32``, ``10.5``, ``0``),
    petite/tall codes (``PS``, ``XLT``), and ``OS`` unchanged, and normalizes ``one size``
    casing to ``One Size``.
    """
    text = "" if size is None else str(size).strip()
    if not text or "(" in text:
        return text
    if text.casefold() in {"one size", "one-size", "onesize"}:
        return "One Size"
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


_EU_WOMEN_US_EQUIVALENTS: dict[int, tuple[str, str]] = {
    32: ("0", "XXS"),
    34: ("2", "XS"),
    36: ("4", "S"),
    38: ("6", "S"),
    40: ("8", "M"),
    42: ("10", "M"),
    44: ("12", "L"),
    46: ("14", "L"),
    48: ("16", "XL"),
}
_EU_WOMEN_PREFIX_RE = re.compile(r"^(?:eu|eur)\s*(\d{2})$", re.IGNORECASE)
_MENS_CHEST_OR_WAIST_CHOICE_RE = re.compile(
    r"(?:3[0-9]\s*-\s*4[0-9]|34-36|38-40|42-44|^(?:3[02468]|4[02468])(?:\"|R|L|S)?$)",
    re.IGNORECASE,
)
_SHOE_HALF_CHOICE_RE = re.compile(r"\b\d{1,2}\.5\b")


def eu_women_size_equivalents(size: Any, *, allow_bare: bool = False) -> tuple[str, str] | None:
    """Map EU women's apparel sizes (32-48) to ``(us_numeric, us_letter)``."""
    text = str(size or "").strip()
    if not text:
        return None
    if m := _EU_WOMEN_PREFIX_RE.fullmatch(text):
        return _EU_WOMEN_US_EQUIVALENTS.get(int(m.group(1)))
    if allow_bare and re.fullmatch(r"\d{2}", text):
        return _EU_WOMEN_US_EQUIVALENTS.get(int(text))
    return None


def _looks_like_apparel_letter_choices(labels: list[str]) -> bool:
    """True when choices look like letter-sized apparel (not shoes or men's waist/chest)."""
    if not labels:
        return False
    if any(_SHOE_HALF_CHOICE_RE.search(label) or _MENS_CHEST_OR_WAIST_CHOICE_RE.search(label) for label in labels):
        return False
    letters = {letter_size(label) or _letters_without_range(label) for label in labels}
    return {"XS", "S", "M"}.issubset(letters)


def _looks_like_us_women_apparel_choices(labels: list[str]) -> bool:
    """True when choices unmistakably identify US women's apparel (women's numeric sizes + letters)."""
    if not _looks_like_apparel_letter_choices(labels):
        return False
    if any("4-6" in label or "8-10" in label for label in labels):
        return True
    trimmed = {label.strip() for label in labels}
    return {"2", "4", "6"}.issubset(trimmed)


def size_choice(size: Any, choices: Iterable[Any], *, women_apparel: bool = False) -> str | None:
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
    if _looks_like_apparel_letter_choices(labels) and (women_apparel or _looks_like_us_women_apparel_choices(labels)):
        eu_equiv = eu_women_size_equivalents(text, allow_bare=True)
        if eu_equiv is not None:
            us_num, us_letter = eu_equiv
            num_spec = parse_size(us_num)
            if num_spec is not None and num_spec.numbers:
                range_matches = [
                    label for label in labels
                    if (cand := parse_size(label)) is not None
                    and cand.numbers
                    and _ranges_overlap(num_spec.numbers, cand.numbers)
                ]
                if len(range_matches) == 1:
                    return range_matches[0]
            for candidate in (us_letter, us_num):
                found_choice = size_choice(candidate, labels)
                if found_choice is not None:
                    cand_spec = parse_size(found_choice)
                    if (
                        num_spec is not None
                        and num_spec.numbers
                        and cand_spec is not None
                        and cand_spec.numbers
                        and not _ranges_overlap(num_spec.numbers, cand_spec.numbers)
                    ):
                        continue
                    return found_choice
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
    "EXTRASMALL": "XS", "XSMALL": "XS", "XSM": "XS", "XSML": "XS", "EXSM": "XS", "EXSML": "XS",
    "SMALL": "S", "SML": "S", "SM": "S",
    "MEDIUM": "M", "MED": "M", "MD": "M",
    "LARGE": "L", "LRG": "L", "LG": "L", "LGE": "L",
    "EXTRALARGE": "XL", "XLARGE": "XL", "XLG": "XL", "XLRG": "XL", "XLGE": "XL",
    "XXLARGE": "XXL", "XXLG": "XXL", "XXLRG": "XXL",
    "XXXLARGE": "XXXL", "XXXLG": "XXXL", "XXXLRG": "XXXL",
}
# Extra Extra Large and Extra Extra Small, as XXL and XXS.
_EXTRA_WORD = re.compile(r"^((?:EXTRA){1,4})(LARGE|LRG|LG|SMALL|SML|SM)$")
# 3X-Large and XX-Small, as 3XL and XXS.
_X_WORD = re.compile(r"^([2-9]?X+)(LARGE|LRG|LG|SMALL|SML|SM)$")
# 2XL, 3XS, and plus sizing's 2X, which is 2XL.
_COUNTED_SIZE = re.compile(r"^([2-9])X([SL]?)$")
# XS, XXL, XXXL.
_REPEATED_SIZE = re.compile(r"^(X*)([SL])$")
_LETTER_SIZE = re.compile(r"[2-9]X[SL]|X?[SL]|M")

# --- Cross-marketplace size parsing and equivalence ---------------------------

_IGNORED_SIZE_TOKENS = frozenset({
    "na", "n/a", "none", "dna", "doesnotapply", "other", "notspecified",
    "unknown", "unreadable", "varies", "multi", "multiple", "assorted",
    "various", "seedescription", "custom", "unspecified",
})
_ONE_SIZE_TOKENS = frozenset({
    "os", "o/s", "onesize", "onesizefitsall", "onesizefitsmost",
    "osfa", "osfm", "freesize",
})
_LETTER_ORDER = ("3XS", "2XS", "XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL", "5XL", "6XL")
_FIT_WORDS = (
    r"petites?|maternity|tall|big|juniors?:?|women'?s|men'?s|youth|kids'?|boys'?|girls'?|"
    r"plus(?:\s+size)?|regular|standard|size|sz|us"
)
_LEADING_FIT_RE = re.compile(rf"^(?:(?:{_FIT_WORDS})\s+)+", re.IGNORECASE)
_TRAILING_FIT_RE = re.compile(rf"(?:\s+(?:{_FIT_WORDS}))+$", re.IGNORECASE)
_DESCRIPTIVE_PAREN_RE = re.compile(r"\s*\([^0-9)]*\)\s*$")
_SPLIT_PAREN_RE = re.compile(r"^(.+?)\s*\(([^)]+)\)\s*(\+?)$")
_FOREIGN_SYSTEM_PREFIX_RE = re.compile(
    r"^(eu|eur|it|fr|uk|au|jp)\s*(\d{1,3}(?:\.5)?)(?:\s*[-/]\s*(\d{1,3}(?:\.5)?))?$",
    re.IGNORECASE,
)
_FOREIGN_SYSTEM_SUFFIX_RE = re.compile(
    r"^(\d{1,3}(?:\.5)?)(?:\s*[-/]\s*(\d{1,3}(?:\.5)?))?\s*(eu|eur|it|fr|uk|au|jp)$",
    re.IGNORECASE,
)
_BRA_CUP_ONLY_RE = re.compile(r"^(aaa|aa|dddd|ddd|dd|ee|ff|[a-k])\s*cup$", re.IGNORECASE)
_BRA_BAND_CUP_RE = re.compile(
    r"^(28|30|32|34|36|38|40|42|44|46|48|50|52|54|56)\s*"
    r"(aaa|aa|dddd|ddd|dd|ee|ff|[a-k])\+?(?:\s*\(([^)]+)\))?(?:\s+us)?$",
    re.IGNORECASE,
)
_MONTHS_EXPLICIT_RE = re.compile(
    r"^(?:baby\s+)?(\d{1,2})\s*(?:[-/]\s*(\d{1,2})\s*)?(?:mo|mos|months?)$",
    re.IGNORECASE,
)
_MONTHS_RANGE_M_RE = re.compile(
    r"^(?:baby\s+)?(\d{1,2})\s*[-/]\s*(\d{1,2})\s*m$",
    re.IGNORECASE,
)
_SINGLE_M_RE = re.compile(r"^(\d{1,2}(?:\.5)?)\s*m$", re.IGNORECASE)
_YEARS_RE = re.compile(r"^(\d{1,2})\s*(?:[-/]\s*(\d{1,2})\s*)?(?:years?|yrs?|y)$", re.IGNORECASE)
_TODDLER_RE = re.compile(r"^([2-6])t$", re.IGNORECASE)
_WAIST_INSEAM_X_RE = re.compile(
    r"^(?:w(?:aist)?\s*)?(\d{2})\s*[x×]\s*(?:l(?:ength)?\s*)?(\d{2})$",
    re.IGNORECASE,
)
_WAIST_INSEAM_WL_RE = re.compile(
    r"^w(?:aist)?\s*(\d{2})\s+l(?:ength)?\s*(\d{2})$",
    re.IGNORECASE,
)
_WAIST_INSEAM_SLASH_RE = re.compile(r"^(?:w(?:aist)?\s*)?(\d{2})\s*/\s*(\d{2})$", re.IGNORECASE)
_SHOE_US_EU_RE = re.compile(
    r"^(?:us\s+)?(\d{1,2}(?:\.5)?)\s*\(\s*(\d{2}(?:\.5)?)\s*\)(\+?)$",
    re.IGNORECASE,
)
_PETITE_LETTER_RE = re.compile(
    r"^(?:P(XXXS|XXS|XS|S|M|L|XL|XXL|XXXL|XXXXL|[1-6]XL?|[2-3]XS)|"
    r"(XXXS|XXS|XS|S|M|L|XL|XXL|XXXL|XXXXL|[1-6]XL?|[2-3]XS)P)$"
)
_TALL_LETTER_RE = re.compile(r"^(XS|S|M|L|XL|XXL|XXXL|XXXXL|[1-6]XL?)T$")
_COUNTED_LETTER_RE = re.compile(r"^([2-6])X([SL]?)$")
_SHORT_WORDS = {"MED": "M", "LG": "L", "XLG": "XL", "XSM": "XS"}
_MEASUREMENT_PREFIX_RE = re.compile(
    r"^(?:waist|w|neck|chest|inseam|length|us|size|sz)\s+",
    re.IGNORECASE,
)
_NUM_PLUS_RE = re.compile(r"^(\d{1,2})\+$")
_NUM_RANGE_RE = re.compile(r"^(\d{1,2}(?:\.5)?)\s*[-/]\s*(\d{1,2}(?:\.5)?)[pwt]?$", re.IGNORECASE)
_NUM_SUIT_LEN_RE = re.compile(r"^(\d{1,2})\s*([srl])$", re.IGNORECASE)
_NUM_SUFFIX_RE = re.compile(r"^(\d{1,2}(?:\.5)?)\s*(?:p|w|x|n|b|d|ee?|ew|2e|4e)$", re.IGNORECASE)
_NUM_PLAIN_RE = re.compile(r"^(\d{1,2}(?:\.5)?)$")
_DOUBLE_ZERO_RE = re.compile(r"^00p?$", re.IGNORECASE)
_DOUBLE_ZERO_RANGE_RE = re.compile(r"^00\s*[-/]\s*0p?$", re.IGNORECASE)
_CUP_EQUIV: dict[str, frozenset[str]] = {
    "DD": frozenset({"DD", "E", "2D"}),
    "E": frozenset({"DD", "E", "2D"}),
    "2D": frozenset({"DD", "E", "2D"}),
    "DDD": frozenset({"DDD", "F", "3D"}),
    "F": frozenset({"DDD", "F", "3D"}),
    "3D": frozenset({"DDD", "F", "3D"}),
    "DDDD": frozenset({"DDDD", "G", "4D"}),
    "G": frozenset({"DDDD", "G", "4D"}),
    "4D": frozenset({"DDDD", "G", "4D"}),
    "H": frozenset({"H", "5D"}),
    "5D": frozenset({"H", "5D"}),
}


@dataclass(frozen=True)
class SizeSpec:
    """Normalized representation of a listing size for cross-marketplace comparison."""

    one_size: bool = False
    system: str = ""
    letters: frozenset[str] = frozenset()
    numbers: tuple[tuple[float, float], ...] = ()
    eu_numbers: tuple[tuple[float, float], ...] = ()
    inseam: float | None = None
    suit_length: str | None = None
    months: tuple[float, float] | None = None
    years: tuple[float, float] | None = None
    bra_band: float | None = None
    bra_cups: frozenset[str] = frozenset()
    double_zero: bool = False


def _canonical_cups(raw_cup: str, paren: str | None = None) -> frozenset[str]:
    cups: set[str] = set()
    for part in (raw_cup, paren or ""):
        token = re.sub(r"[^A-Z0-9]+", "", part.upper())
        if not token:
            continue
        cups.update(_CUP_EQUIV.get(token, frozenset({token})))
    return frozenset(cups)


def _ranges_overlap(
    left: tuple[tuple[float, float], ...],
    right: tuple[tuple[float, float], ...],
) -> bool:
    return any(a0 <= b1 and b0 <= a1 for a0, a1 in left for b0, b1 in right)


def _parse_single_letter(token: str) -> frozenset[str] | None:
    cleaned = _LEADING_FIT_RE.sub("", token.strip())
    cleaned = _TRAILING_FIT_RE.sub("", cleaned).strip()
    if not cleaned:
        return None
    compact = re.sub(r"[\s.\-]+", "", cleaned.upper())
    compact = _SHORT_WORDS.get(compact, compact)
    compact = _abbreviate_words(compact)
    if petite := _PETITE_LETTER_RE.fullmatch(compact):
        compact = petite.group(1) or petite.group(2) or compact
    elif tall := _TALL_LETTER_RE.fullmatch(compact):
        compact = tall.group(1)
    if compact == "0X":
        return frozenset({"0X", "L", "XL"})
    if compact in {"1X", "1XL"}:
        return frozenset({"XL"})
    if compact == "M":
        return frozenset({"M"})
    if counted := _COUNTED_LETTER_RE.fullmatch(compact):
        num = int(counted.group(1))
        direction = counted.group(2)
        if num == 6 and not direction:
            # 6X in kids sizing (Poshmark Girls 6X) is numeric 6, not 6XL.
            return None
        return frozenset({f"{num}X{direction or 'L'}"})
    if repeated := _REPEATED_SIZE.fullmatch(compact):
        xs, letter = len(repeated.group(1)), repeated.group(2)
        code = f"{xs}X{letter}" if xs > 1 else "X" * xs + letter
        return frozenset({code})
    return None


def _parse_letters(text: str) -> frozenset[str] | None:
    cleaned = _LEADING_FIT_RE.sub("", text.strip())
    cleaned = _TRAILING_FIT_RE.sub("", cleaned).strip()
    if not cleaned:
        return None
    folded = re.sub(r"\s+", " ", cleaned.casefold())
    if folded in {"xxs and below", "xxs & below"}:
        return frozenset({"2XS", "3XS"})
    if cleaned.endswith("+"):
        base = _parse_single_letter(cleaned[:-1])
        if base and len(base) == 1:
            code = next(iter(base))
            if code in _LETTER_ORDER:
                idx = _LETTER_ORDER.index(code)
                return frozenset(_LETTER_ORDER[idx:])
        return None
    single = _parse_single_letter(cleaned)
    if single is not None:
        return single
    parts = [part.strip() for part in re.split(r"\s*[/\-]\s*", cleaned) if part.strip()]
    if len(parts) == 2:
        left = _parse_single_letter(parts[0])
        right = _parse_single_letter(parts[1])
        if left and right:
            return left | right
    return None


def _parse_numeric(text: str) -> SizeSpec | None:
    cleaned = _MEASUREMENT_PREFIX_RE.sub("", text.strip())
    cleaned = _MEASUREMENT_UNIT.sub("", cleaned).strip()
    cleaned = _LEADING_FIT_RE.sub("", cleaned)
    cleaned = _TRAILING_FIT_RE.sub("", cleaned).strip()
    if not cleaned:
        return None
    if _DOUBLE_ZERO_RE.fullmatch(cleaned):
        return SizeSpec(double_zero=True)
    if _DOUBLE_ZERO_RANGE_RE.fullmatch(cleaned):
        return SizeSpec(double_zero=True, numbers=((0.0, 0.0),))
    if plus := _NUM_PLUS_RE.fullmatch(cleaned):
        return SizeSpec(numbers=((float(plus.group(1)), 99.0),))
    if rng := _NUM_RANGE_RE.fullmatch(cleaned):
        lo, hi = float(rng.group(1)), float(rng.group(2))
        if lo <= hi and (hi - lo) <= 4.0:
            return SizeSpec(numbers=((lo, hi),))
        if lo < 20.0 and hi >= 23.0:
            # Juniors dual tag like 11/30 (size 11, waist 30).
            return SizeSpec(numbers=((lo, lo), (hi, hi)))
        return None
    if suit := _NUM_SUIT_LEN_RE.fullmatch(cleaned):
        num = float(suit.group(1))
        return SizeSpec(numbers=((num, num),), suit_length=suit.group(2).upper())
    if suffixed := _NUM_SUFFIX_RE.fullmatch(cleaned):
        num = float(suffixed.group(1))
        return SizeSpec(numbers=((num, num),))
    if plain := _NUM_PLAIN_RE.fullmatch(cleaned):
        num = float(plain.group(1))
        return SizeSpec(numbers=((num, num),))
    return None


def parse_size(raw: Any) -> SizeSpec | None:
    """Parse a marketplace or General size string into a comparable ``SizeSpec``, or None when ignored/unknown."""
    text = str(raw or "").strip()
    text = re.sub(r"\s*·\s*.*$", "", text).strip()
    if not text:
        return None
    compact_check = re.sub(r"[^a-z0-9/]+", "", text.casefold())
    if compact_check in _IGNORED_SIZE_TOKENS:
        return None
    if compact_check in _ONE_SIZE_TOKENS or _one_size(text):
        return SizeSpec(one_size=True)
    folded = re.sub(r"\s+", " ", text.casefold()).strip()
    if folded in {"newborn", "nb"}:
        return SizeSpec(months=(0.0, 0.0))
    if folded == "preemie":
        return SizeSpec(months=(-1.0, -1.0))

    if foreign := _FOREIGN_SYSTEM_PREFIX_RE.fullmatch(folded):
        sys_code = "eu" if foreign.group(1) == "eur" else foreign.group(1)
        lo = float(foreign.group(2))
        hi = float(foreign.group(3) or lo)
        return SizeSpec(
            system=sys_code,
            numbers=((lo, hi),),
            eu_numbers=((lo, hi),) if sys_code == "eu" else (),
        )
    if foreign := _FOREIGN_SYSTEM_SUFFIX_RE.fullmatch(folded):
        sys_code = "eu" if foreign.group(3) == "eur" else foreign.group(3)
        lo = float(foreign.group(1))
        hi = float(foreign.group(2) or lo)
        return SizeSpec(
            system=sys_code,
            numbers=((lo, hi),),
            eu_numbers=((lo, hi),) if sys_code == "eu" else (),
        )

    if cup_only := _BRA_CUP_ONLY_RE.fullmatch(folded):
        return SizeSpec(bra_cups=_canonical_cups(cup_only.group(1)))
    if bra := _BRA_BAND_CUP_RE.fullmatch(folded):
        return SizeSpec(
            bra_band=float(bra.group(1)),
            bra_cups=_canonical_cups(bra.group(2), bra.group(3)),
        )

    if months := (_MONTHS_EXPLICIT_RE.fullmatch(folded) or _MONTHS_RANGE_M_RE.fullmatch(folded)):
        lo = float(months.group(1))
        hi = float(months.group(2) or lo)
        return SizeSpec(months=(lo, hi), years=(2.0, 2.0) if lo == hi == 24.0 else None)
    if single_m := _SINGLE_M_RE.fullmatch(folded):
        val = float(single_m.group(1))
        if val in {3.0, 6.0, 9.0, 12.0, 18.0, 24.0}:
            return SizeSpec(
                months=(val, val),
                years=(2.0, 2.0) if val == 24.0 else None,
                numbers=((val, val),) if val <= 16.0 else (),
            )
        if val <= 18.0:
            return SizeSpec(numbers=((val, val),))

    if years := _YEARS_RE.fullmatch(folded):
        lo = float(years.group(1))
        hi = float(years.group(2) or lo)
        return SizeSpec(years=(lo, hi))
    if toddler := _TODDLER_RE.fullmatch(folded):
        val = float(toddler.group(1))
        return SizeSpec(years=(val, val), numbers=((val, val),))

    if pair := (_WAIST_INSEAM_X_RE.fullmatch(folded) or _WAIST_INSEAM_WL_RE.fullmatch(folded)):
        waist, inseam = float(pair.group(1)), float(pair.group(2))
        return SizeSpec(numbers=((waist, waist),), inseam=inseam)
    if slash_pair := _WAIST_INSEAM_SLASH_RE.fullmatch(folded):
        first, second = int(slash_pair.group(1)), int(slash_pair.group(2))
        if first > second and 23 <= first <= 64 and 24 <= second <= 40:
            return SizeSpec(numbers=((float(first), float(first)),), inseam=float(second))

    if shoe := _SHOE_US_EU_RE.fullmatch(folded):
        us, eu = float(shoe.group(1)), float(shoe.group(2))
        if us <= 20.0 and eu >= 30.0:
            is_plus = bool(shoe.group(3))
            return SizeSpec(
                numbers=((us, 20.0),) if is_plus else ((us, us),),
                eu_numbers=((eu, 60.0),) if is_plus else ((eu, eu),),
            )

    if split_paren := _SPLIT_PAREN_RE.fullmatch(text):
        prefix, inside, trailing_plus = split_paren.group(1).strip(), split_paren.group(2).strip(), split_paren.group(3)
        prefix_letters = _parse_letters(prefix + trailing_plus)
        inside_num = _parse_numeric(inside)
        if prefix_letters and inside_num and (inside_num.numbers or inside_num.double_zero):
            return SizeSpec(
                letters=prefix_letters,
                numbers=inside_num.numbers,
                double_zero=inside_num.double_zero,
            )

    # Strip non-numeric descriptive parentheticals such as "(adult)", "(Toddler Boy)", "(Little Girl)".
    stripped = _DESCRIPTIVE_PAREN_RE.sub("", text).strip()
    letters = _parse_letters(stripped)
    if letters is not None:
        return SizeSpec(letters=letters)
    return _parse_numeric(stripped)


def _has_numeric(spec: SizeSpec) -> bool:
    return bool(spec.numbers or spec.double_zero)


def _numeric_compatible(left: SizeSpec, right: SizeSpec) -> bool:
    if left.inseam is not None and right.inseam is not None and left.inseam != right.inseam:
        return False
    if left.suit_length is not None and right.suit_length is not None and left.suit_length != right.suit_length:
        return False
    if left.double_zero and right.double_zero:
        return True
    if left.numbers and right.numbers and _ranges_overlap(left.numbers, right.numbers):
        return True
    return False


def sizes_compatible(left: SizeSpec | None, right: SizeSpec | None) -> bool:
    """Whether two parsed sizes can represent the same item without contradiction."""
    if left is None or right is None:
        return True
    if left.one_size or right.one_size:
        return left.one_size == right.one_size
    if left.system != right.system:
        if left.system == "eu" and right.eu_numbers:
            return _ranges_overlap(left.eu_numbers, right.eu_numbers)
        if right.system == "eu" and left.eu_numbers:
            return _ranges_overlap(left.eu_numbers, right.eu_numbers)
        return True
    if left.bra_cups and right.bra_cups:
        if left.bra_band is not None and right.bra_band is not None and left.bra_band != right.bra_band:
            return False
        return bool(left.bra_cups & right.bra_cups)
    if left.months is not None and right.months is not None:
        return left.months[0] <= right.months[1] and right.months[0] <= left.months[1]
    if left.years is not None and right.years is not None:
        return left.years[0] <= right.years[1] and right.years[0] <= left.years[1]
    if left.letters and right.letters:
        return bool(left.letters & right.letters)
    if _has_numeric(left) and _has_numeric(right):
        return _numeric_compatible(left, right)
    return True


def size_subsumes_both(general: SizeSpec, left: SizeSpec, right: SizeSpec) -> bool:
    """True when ``general`` is a range/composite size covering both ``left`` and ``right`` on a shared scale."""
    if general.system != left.system or general.system != right.system:
        return False
    if general.letters and left.letters and right.letters:
        if (general.letters & left.letters) and (general.letters & right.letters):
            return True
    if _has_numeric(general) and _has_numeric(left) and _has_numeric(right):
        if _numeric_compatible(general, left) and _numeric_compatible(general, right):
            return True
    if general.months is not None and left.months is not None and right.months is not None:
        if (
            general.months[0] <= left.months[1]
            and left.months[0] <= general.months[1]
            and general.months[0] <= right.months[1]
            and right.months[0] <= general.months[1]
        ):
            return True
    if general.years is not None and left.years is not None and right.years is not None:
        if (
            general.years[0] <= left.years[1]
            and left.years[0] <= general.years[1]
            and general.years[0] <= right.years[1]
            and right.years[0] <= general.years[1]
        ):
            return True
    return False
