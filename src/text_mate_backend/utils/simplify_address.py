"""Document-level form-of-address detection for the simplification pipeline.

The rewrite rules tell the model to mirror the form of address the *input* uses,
with the formal form as the fallback when the input does not address the reader
(``SIMPLIFY_STYLE_DE`` §1, ``GENERIC_SIMPLIFY_INSTRUCTIONS`` Language section). In
CHUNKED mode the rewrite input is one merged unit, so that rule is judged per
unit: a «du» document whose later units happen not to address the reader would
come back formal there, and reassembly would mix «du» and «Sie» in one document.

``detect_address_form`` classifies the *whole document* once, before any rewrite,
so every unit rewrite can be told the document's form explicitly. The formal
fallback then applies only when the whole document has no direct address —
exactly what the rules already say. ``None`` means "no extra instruction": the
block is omitted and the rules' own mirror-or-formal wording applies.

The detection is a deliberately plain whole-word marker count, not a parser: it
only has to steer the prompt, and languages without a T–V distinction (English
and others) have no pronoun choice to steer, so they always return ``None``.
"""

from __future__ import annotations

import re
from typing import Literal

AddressForm = Literal["formal", "informal"]
"""Which side of the T–V distinction a document is on."""

#: Unambiguous formal-address markers per language, matched case-sensitively as
#: whole words. Excluded on purpose: German lowercase «ihr» (doubles as
#: "her/their"), Italian «La»/«Le»/«voi» (doubles as sentence-initial article or
#: varies by region), French «ton» (doubles as the noun). A missed marker costs
#: nothing — the rules' existing behaviour stays in force; a false marker would
#: actively flip the address.
_FORMAL_MARKERS: dict[str, tuple[str, ...]] = {
    "de": ("Sie", "Ihnen", "Ihr", "Ihre", "Ihren", "Ihrer", "Ihres"),
    "fr": ("vous", "votre", "vos"),
    "it": ("Lei",),
}

#: Unambiguous informal-address markers per language, same rules as above.
_INFORMAL_MARKERS: dict[str, tuple[str, ...]] = {
    "de": ("du", "dich", "dir", "dein", "deine", "deinen", "deiner", "deines", "euch", "euer", "eure", "euren"),
    "fr": ("tu", "te", "toi", "ta", "tes"),
    "it": ("tu", "ti", "te", "tuo", "tua", "tuoi", "tue"),
}


def normalize_language(language: str | None) -> str | None:
    """``"FR-CH"`` -> ``"fr"``; empty and ``None`` stay ``None``."""
    if not language:
        return None
    return language.strip().lower().split("-")[0] or None


def _count_markers(text: str, markers: tuple[str, ...]) -> int:
    return sum(len(re.findall(rf"\b{re.escape(marker)}\b", text)) for marker in markers)


def detect_address_form(text: str, language: str | None) -> AddressForm | None:
    """The document's dominant form of address, or ``None`` when there is none.

    Counts unambiguous markers over the whole text; the majority wins, and a tie
    (including "no markers at all") is no verdict — the rules' formal fallback
    covers that case. Languages without a T–V distinction always return ``None``.

    >>> detect_address_form("Wir bitten Sie, das Formular auszufüllen. Danke für Ihre Mithilfe.", "de")
    'formal'
    >>> detect_address_form("Bring deinen Ausweis mit. Wir melden uns bei dir.", "de")
    'informal'
    >>> detect_address_form("Das Formular ist auf der nächsten Seite beschrieben.", "de")
    >>> detect_address_form("Nous vous prions de bien vouloir signer le formulaire.", "fr")
    'formal'
    >>> detect_address_form("Apporte ta carte d'identité. On te contacte.", "fr")
    'informal'
    >>> detect_address_form("Please bring your identity card.", "en")
    >>> detect_address_form("La legge dice che il modulo deve essere firmato.", "it")
    >>> detect_address_form("Il modulo è gratuito, Lei deve solo firmarlo.", "it")
    'formal'
    """
    key = normalize_language(language)
    if key is None:
        return None
    formal = _FORMAL_MARKERS.get(key)
    informal = _INFORMAL_MARKERS.get(key)
    if formal is None or informal is None:
        return None
    formal_count = _count_markers(text, formal)
    informal_count = _count_markers(text, informal)
    if formal_count > informal_count:
        return "formal"
    if informal_count > formal_count:
        return "informal"
    return None
