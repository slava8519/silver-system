"""The short, structured brief written by AI for a Gantt summary row."""

from __future__ import annotations
import re

# Keep one semantic order across languages, including existing Russian cards.
SECTIONS = ("Сделано", "Дальше", "Мешает", "Риск", "Срок", "Решение")
EN_SECTIONS = ("Done", "Next", "Blocker", "Risk", "Due date", "Decision")
SECTION_ORDER = {label: i for labels in (SECTIONS, EN_SECTIONS) for i, label in enumerate(labels)}
SECTION_ORDER.update({"Outcome": 0, "Blockers": 2})


def validate_group_brief(text: str) -> None:
    if not isinstance(text, str) or not text.strip() or len(text.strip()) > 700:
        raise ValueError("Укажите сводку длиной до 700 знаков.")
    lead, *parts = re.split(r"\s+•\s+", text.strip())
    lead_label, separator, lead_text = lead.partition(":")
    field_in_lead = separator and lead_label in SECTION_ORDER and (lead_label != "Outcome" or not lead_text.strip())
    if not lead.strip() or len(lead) > 160 or field_in_lead:
        raise ValueError("Начните сводку с одной итоговой фразы до 160 знаков.")
    if not parts:
        raise ValueError("После итога добавьте подтверждённый раздел через « • », например «Дальше: …».")
    last = -1
    for part in parts:
        label, sep, content = part.partition(":")
        if not sep or label not in SECTION_ORDER or not content.strip() or len(content.strip()) > 240:
            raise ValueError("Каждому разделу нужны подпись и от 1 до 240 знаков текста.")
        position = SECTION_ORDER[label]
        if position <= last or (lead_label == "Outcome" and separator and label == "Outcome"):
            raise ValueError("Используйте каждый раздел один раз, в порядке " + " → ".join(SECTIONS) + ".")
        last = position
    if "•" in lead or any("•" in part for part in parts):
        raise ValueError("Разделяйте поля сводки знаком « • » с пробелами.")
