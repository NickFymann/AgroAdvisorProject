"""Read explicit crop and criterion constraints from the current question."""

from __future__ import annotations

import re
from dataclasses import dataclass


# Only words denoting the ten shipped profiles are inflected. A newly imported
# profile is recognized by its full name, with no guessed declension.
_CROP_WORDS = {
    "2114": r"пшениц[а-я]*",
    "1232": r"ячмен[а-яь]*",
    "1191": r"(?:подсолнечник[а-я]*|подсолнух[а-я]*)",
    "238663": r"кукуруз[а-я]*",
    "549": r"рапс[а-я]*",
    "1721": r"горох[а-я]*",
    "1150": r"со(?:я|и|ей|ею|е|ю)",
    "1929": r"(?:рож[а-яь]*|ржи)",
    "8280": r"прос(?:о|а|у|ом|е)",
    "48742": r"свекл[а-я]*",
}
_METRIC_WORDS = {
    "soil_ph": r"(?:ph|кислотност[а-я]*)",
    "annual_precipitation": r"осадк[а-я]*",
    "temperature": r"температур[а-я]*",
}


def _normalized(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _contains(question: str, pattern: str) -> bool:
    return re.search(rf"(?<!\w)(?:{pattern})(?!\w)", question) is not None


def _matches(question: str, pattern: str):
    return re.finditer(rf"(?<!\w)(?:{pattern})(?!\w)", question)


@dataclass(frozen=True)
class QuestionFocus:
    crop_ids: frozenset[str] | None
    metrics: frozenset[str] | None
    pairs: frozenset[tuple[str, str]] | None = None
    excluded_pairs: frozenset[tuple[str, str]] = frozenset()


def extract_question_focus(question: str, cards: list[dict]) -> QuestionFocus:
    normalized = _normalized(question)
    clauses = []
    cursor = 0
    separator_before = None
    for separator in re.finditer(r"(?<!\w)(?:и|а|но)(?!\w)|[;,./!?+\n]", normalized):
        clauses.append((cursor, separator.start(), separator_before))
        cursor = separator.end()
        separator_before = separator.group()
    clauses.append((cursor, len(normalized), separator_before))
    negative_clauses = []
    negative_scope = False
    for start, end, preceding_separator in clauses:
        if preceding_separator not in {"и", "+", "/"}:
            negative_scope = False
        clause_text = normalized[start:end]
        if re.match(r"\s*не\s+только(?!\w)", clause_text):
            negative_scope = False
        elif re.match(r"\s*не(?!\w)", clause_text):
            negative_scope = True
        if negative_scope:
            negative_clauses.append((start, end))

    def is_negative(start: int, end: int) -> bool:
        return any(left <= start and end <= right for left, right in negative_clauses)

    names = {card["crop_id"]: _normalized(card["name_ru"]) for card in cards}
    all_full_hits = [
        (hit.start(), hit.end(), crop_id)
        for crop_id, name in names.items()
        for hit in _matches(normalized, re.escape(name))
    ]
    # A full, longer name wins over another active name contained within it.
    all_full_hits = [
        (start, end, crop_id) for start, end, crop_id in all_full_hits
        if not any(other_start <= start and end <= other_end and
                   other_end - other_start > end - start
                   for other_start, other_end, _ in all_full_hits)
    ]
    full_hits = [hit for hit in all_full_hits if not is_negative(hit[0], hit[1])]
    negative_crop_hits = [hit for hit in all_full_hits if is_negative(hit[0], hit[1])]
    crop_hits = list(full_hits)
    matched = {crop_id for _, _, crop_id in full_hits}
    ambiguous = any(list(names.values()).count(names[crop_id]) > 1 for crop_id in matched)
    for card in cards:
        crop_id = card["crop_id"]
        known_pattern = _CROP_WORDS.get(crop_id)
        if not known_pattern:
            continue
        alias_is_shared = any(
            other_id != crop_id and _contains(name, known_pattern)
            for other_id, name in names.items()
        )
        for hit in _matches(normalized, known_pattern):
            if any(hit.start() < end and start < hit.end()
                   for start, end, _ in all_full_hits):
                continue
            if alias_is_shared:
                if not is_negative(hit.start(), hit.end()):
                    ambiguous = True
            elif is_negative(hit.start(), hit.end()):
                negative_crop_hits.append((hit.start(), hit.end(), crop_id))
            else:
                matched.add(crop_id)
                crop_hits.append((hit.start(), hit.end(), crop_id))

    # Ambiguous active names and shared generic aliases cannot safely restrict
    # a model choice. Leave that part of the question unconstrained.
    crops = frozenset(matched) if matched and not ambiguous else None
    all_metric_hits = [
        (hit.start(), hit.end(), metric)
        for metric, pattern in _METRIC_WORDS.items()
        for hit in _matches(normalized, pattern)
    ]
    metric_hits = [hit for hit in all_metric_hits if not is_negative(hit[0], hit[1])]
    metrics = frozenset(metric for _, _, metric in metric_hits)
    excluded_pairs = set()
    for start, end in negative_clauses:
        clause_crops = {crop_id for left, right, crop_id in negative_crop_hits
                        if start <= left and right <= end}
        clause_metrics = {metric for left, right, metric in all_metric_hits
                          if start <= left and right <= end}
        if len(clause_crops) == len(clause_metrics) == 1:
            excluded_pairs.add((next(iter(clause_crops)), next(iter(clause_metrics))))
    pairs = None
    if crops is not None and len(crops) > 1 and len(metrics) > 1:
        clause_pairs = set()
        all_named_clauses_paired = True
        for start, end, _ in clauses:
            if (start, end) in negative_clauses:
                continue
            clause_crops = {crop_id for left, right, crop_id in crop_hits
                            if start <= left and right <= end}
            clause_metrics = {metric for left, right, metric in metric_hits
                              if start <= left and right <= end}
            if not clause_crops and not clause_metrics:
                continue
            if len(clause_crops) == len(clause_metrics) == 1:
                clause_pairs.add((next(iter(clause_crops)), next(iter(clause_metrics))))
            else:
                all_named_clauses_paired = False
                break
        if (
            all_named_clauses_paired and len(clause_pairs) > 1
            and {crop_id for crop_id, _ in clause_pairs} == crops
            and {metric for _, metric in clause_pairs} == metrics
        ):
            pairs = frozenset(clause_pairs)
    return QuestionFocus(crops, metrics or None, pairs, frozenset(excluded_pairs))
