"""Stateless Unicode normalization and Russian/English lightweight stemming.

Layer 0 module: pure Python stdlib with zero imports from other second_brain modules.
"""

from __future__ import annotations

import re
import unicodedata


_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_STOP_WORDS = set("""
    а без бы был была было были в во где для до его ее за и из или к как какой
    какая какие какое каких какому на над о об от по под при с со у чем чему
    через что этот эта это the a an is at by for of on to what where which
""".split())

# Prefix queries cover common Russian case endings without a dictionary.
_ENDINGS = (
    "иями", "ями", "ами", "ого", "его", "ыми", "ими", "ому", "ему",
    "лась", "лось", "лся", "лись",
    "ом", "ем", "ой", "ей", "ым", "им", "ах", "ях", "ам", "ям", "ии", "ия",
    "ую", "юю", "ая", "яя", "ые", "ие", "ое", "ее", "ый", "ий",
    "а", "я", "у", "ю", "е", "ы", "и", "ь",
)


def _normalize(text):
    return unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")


def word_stems(text):
    """Yield normalized search terms in order, keeping phrase boundaries comparable."""
    for word in _WORD.findall(_normalize(text)):
        if word in _STOP_WORDS:
            continue
        for ending in _ENDINGS:
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                word = word[:-len(ending)]
                break
        yield word
