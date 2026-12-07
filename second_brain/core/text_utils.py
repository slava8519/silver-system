"""Stateless Unicode normalization and Russian/English lightweight stemming.

Layer 0 module: pure Python stdlib with zero imports from other second_brain modules.
"""

from __future__ import annotations

import re
from typing import Iterator
import unicodedata


WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
STOP_WORDS = set("""
    а без бы был была было были в во где для до его ее за и из или к как какой
    какая какие какое каких какому на над о об от по под при с со у чем чему
    через что этот эта это the a an and is at by for not of on or to what where which
""".split())

# Prefix queries cover common Russian case and verb endings without a dictionary.
ENDINGS = (
    "иться", "аться", "яться", "еться", "уться", "оться",
    "иями", "ями", "ами", "ого", "его", "ыми", "ими", "ому", "ему",
    "лась", "лось", "лись", "ться",
    "или", "ила", "ило", "ить", "али", "ала", "ало", "ать",
    "яли", "яла", "яло", "ять", "ели", "ела", "ело", "еть",
    "ули", "ула", "уло", "уть", "оть", "лся",
    "ом", "ем", "ой", "ей", "ым", "им", "ах", "ях", "ам", "ям", "ии", "ия",
    "ую", "юю", "ая", "яя", "ые", "ие", "ое", "ее", "ый", "ий",
    "а", "я", "у", "ю", "е", "ы", "и", "ь",
)
_LONG_STEM_ENDINGS = ("ил", "ал", "ял", "ел")


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")


def word_stems(text: str) -> Iterator[str]:
    """Yield normalized search terms in order, keeping phrase boundaries comparable."""
    for word in WORD_RE.findall(normalize(text)):
        if word in STOP_WORDS:
            continue
        stemmed = False
        for ending in ENDINGS:
            if word.endswith(ending) and len(word) - len(ending) >= 3:
                word = word[:-len(ending)]
                stemmed = True
                break
        if not stemmed:
            for ending in _LONG_STEM_ENDINGS:
                if word.endswith(ending) and len(word) - len(ending) >= 4:
                    word = word[:-len(ending)]
                    break
        yield word
