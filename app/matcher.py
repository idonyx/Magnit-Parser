from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from .magnit import MagnitClient, MagnitError, Product
from .parsing import SourceItem
from .utils import (
    clean_space,
    extract_weight_g,
    fix_ocr_text,
    is_stop_word,
    normalize_text,
    token_set,
    word_tokens,
)

log = logging.getLogger(__name__)


@dataclass
class ScoredProduct:
    product: Product
    score: float
    coverage: float
    sequence: float
    weight_note: str = ""


@dataclass
class MatchOutcome:
    status: str  # high | maybe | none | error
    candidates: list[ScoredProduct] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    error: str = ""


def _clean_query(value: str) -> str:
    result = clean_space(value)
    result = re.sub(r"^[^\wА-Яа-яЁё0-9]+", "", result)
    result = re.sub(r"\s*[|•·]+\s*", " ", result)
    result = re.sub(r"\s+", " ", result).strip(" -;,")
    return result


def build_queries(item: SourceItem) -> list[str]:
    queries: list[str] = []
    seen: set[str] = set()
    for name in item.all_names():
        candidates = [_clean_query(name)]
        fixed = fix_ocr_text(name)
        if normalize_text(fixed) != normalize_text(name):
            candidates.insert(0, _clean_query(fixed))
        for query in candidates:
            key = normalize_text(query)
            if len(query) < 3 or key in seen:
                continue
            seen.add(key)
            queries.append(query)
    # Keep the primary name first; alternate OCR spellings are fallbacks.
    return queries[:3]


_LOW_VALUE_TOKENS = {
    "шт", "кг", "г", "гр", "мл", "л", "уп", "упак", "упаковка",
}


def _token_weight(token: str) -> float:
    if is_stop_word(token):
        return 0.15
    if token in _LOW_VALUE_TOKENS:
        return 0.20
    if token.isdigit():
        return 0.35
    if len(token) <= 2:
        return 0.35
    # Longer words are usually brands, varieties or product types.
    return 0.7 + min(len(token), 10) / 12.0


def _soft_token_score(left: str, right: str) -> float:
    if left == right:
        return 1.0
    if len(left) < 4 or len(right) < 4:
        return 0.0
    if left.startswith(right) or right.startswith(left):
        return 0.94 if min(len(left), len(right)) >= 5 else 0.80
    ratio = SequenceMatcher(None, left, right).ratio()
    if ratio >= 0.84:
        return ratio
    return 0.0


def score_product(source_name: str, product: Product) -> tuple[float, float, float, str]:
    src_tokens = token_set(source_name)
    cand_tokens = product.tokens
    # Drop the most trivial units from coverage weighting; weight is handled separately.
    src_weighted = {t: _token_weight(t) for t in src_tokens if t not in _LOW_VALUE_TOKENS}
    if not src_weighted:
        return 0.0, 0.0, 0.0, ""
    total_weight = sum(src_weighted.values())
    matched_weight = 0.0
    for token, weight in src_weighted.items():
        best = 0.0
        for candidate in cand_tokens:
            best = max(best, _soft_token_score(token, candidate))
            if best >= 1.0:
                break
        matched_weight += weight * best
    coverage = matched_weight / total_weight if total_weight else 0.0
    seq = SequenceMatcher(None, normalize_text(source_name), normalize_text(product.name)).ratio()

    # Latin brand names (Kinder, Felix, Milka, Sen Soy, FitActive...) are strong
    # identifiers. A different brand must never be presented as "similar".
    latin_source = {
        token for token in src_weighted
        if re.search(r"[a-z]", token) and len(token) >= 3 and not is_stop_word(token)
    }
    if latin_source:
        brand_matched = False
        for token in latin_source:
            best = max((_soft_token_score(token, candidate) for candidate in cand_tokens), default=0.0)
            if best >= 0.84:
                brand_matched = True
                break
        if not brand_matched:
            return 0.0, coverage, seq, "бренд не совпал"

    weight_note = ""
    weight_bonus = 0.0
    src_weight = extract_weight_g(source_name)
    cand_weight = product.weight_g if product.weight_g is not None else extract_weight_g(product.name)
    if src_weight is not None and cand_weight is not None:
        if src_weight == cand_weight:
            weight_bonus = 0.12
            weight_note = "вес совпал"
        elif abs(src_weight - cand_weight) <= 2:
            weight_bonus = 0.08
            weight_note = "вес почти совпал"
        else:
            # A different weight is usually a different SKU. Do not show it as a match.
            return 0.0, coverage, seq, "вес не совпал"
    elif src_weight is not None and cand_weight is None:
        weight_bonus = -0.04
        weight_note = "вес не указан в названии Магнита"
    elif src_weight is None and product.weight_g is not None:
        weight_note = "вес есть только у Магнита"

    # Extra candidate tokens are not heavily penalised: the store title often adds
    # flavour/manufacturer details that the source list omits. Sequence ratio keeps
    # unrelated long titles from winning.
    score = 0.74 * coverage + 0.20 * seq + weight_bonus
    return max(0.0, min(1.0, score)), coverage, seq, weight_note


def _rank_for_query(source_name: str, products: list[Product]) -> list[ScoredProduct]:
    scored: list[ScoredProduct] = []
    for product in products:
        score, coverage, sequence, note = score_product(source_name, product)
        if score > 0:
            scored.append(
                ScoredProduct(
                    product=product,
                    score=score,
                    coverage=coverage,
                    sequence=sequence,
                    weight_note=note,
                )
            )
    scored.sort(key=lambda item: item.score, reverse=True)
    return scored


def find_matches(client: MagnitClient, item: SourceItem, max_queries: int = 2) -> MatchOutcome:
    queries = build_queries(item)
    all_queries: list[str] = []
    best_by_id: dict[str, ScoredProduct] = {}
    errors: list[str] = []
    for query in queries[:max_queries]:
        all_queries.append(query)
        try:
            products = client.search(query)
        except MagnitError as exc:
            errors.append(str(exc))
            if "429" in str(exc) or "403" in str(exc) or "антибот" in str(exc).lower():
                break
            continue
        ranked = _rank_for_query(item.name, products)
        for scored in ranked:
            pid = scored.product.product_id
            previous = best_by_id.get(pid)
            if previous is None or scored.score > previous.score:
                best_by_id[pid] = scored
        if ranked:
            top = ranked[0]
            second = ranked[1].score if len(ranked) > 1 else 0.0
            if top.score >= 0.78 and (top.score - second) >= 0.08:
                # A clear winner on the first query; no need to spend another request.
                break

    ranked_all = sorted(best_by_id.values(), key=lambda x: x.score, reverse=True)
    if not ranked_all:
        if errors:
            return MatchOutcome(status="error", queries=all_queries, error="; ".join(dict.fromkeys(errors))[:400])
        return MatchOutcome(status="none", queries=all_queries)

    top = ranked_all[0]
    second_score = ranked_all[1].score if len(ranked_all) > 1 else 0.0
    margin = top.score - second_score
    log.info(
        "match query=%r top=%r %.3f (cov=%.2f seq=%.2f) second=%.3f margin=%.3f",
        all_queries,
        top.product.name,
        top.score,
        top.coverage,
        top.sequence,
        second_score,
        margin,
    )
    high = top.score >= 0.78 and (margin >= 0.08 or len(ranked_all) == 1)
    maybe = top.score >= 0.50
    if high:
        return MatchOutcome(status="high", candidates=[top], queries=all_queries)
    if maybe:
        threshold = max(0.50, top.score - 0.12)
        candidates = [c for c in ranked_all if c.score >= threshold][:3]
        return MatchOutcome(status="maybe", candidates=candidates, queries=all_queries)
    return MatchOutcome(status="none", candidates=[], queries=all_queries)
