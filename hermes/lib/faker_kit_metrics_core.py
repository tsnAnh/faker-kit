from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TypedDict

LOW_SAMPLE = 20


class Variant(TypedDict):
    value: float | None
    count: int | None
    n: int | None


class Measure(TypedDict):
    id: str
    label: str
    kind: str
    value: float | None
    count: int | None
    n: int | None
    low_sample: bool
    scope: str
    source: str
    definition: str
    variants: dict[str, Variant]
    detail: dict[str, object]


def share(count: int, n: int) -> float | None:
    return count / n if n else None


def variant(count: int, n: int) -> Variant:
    return {"value": share(count, n), "count": count, "n": n}


def number_variant(value: float | None, n: int | None = None) -> Variant:
    return {"value": value, "count": None, "n": n}


def count_variant(count: int) -> Variant:
    return {"value": float(count), "count": count, "n": None}


def percentile(values: Iterable[float], fraction: float) -> float | None:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))] if ordered else None


def ratio_measure(measure_id: str, label: str, count: int, n: int, *, scope: str, source: str, definition: str,
                  variants: Mapping[str, Variant] | None = None, detail: Mapping[str, object] | None = None) -> Measure:
    return {"id": measure_id, "label": label, "kind": "ratio", "value": share(count, n), "count": count, "n": n, "low_sample": n < LOW_SAMPLE, "scope": scope, "source": source,
            "definition": definition, "variants": dict(variants or {}), "detail": dict(detail or {})}


def count_measure(measure_id: str, label: str, count: int, n: int | None, *, scope: str, source: str, definition: str,
                  variants: Mapping[str, Variant] | None = None, detail: Mapping[str, object] | None = None) -> Measure:
    return {"id": measure_id, "label": label, "kind": "count", "value": count, "count": count, "n": n, "low_sample": (n if n is not None else count) < LOW_SAMPLE, "scope": scope, "source": source,
            "definition": definition, "variants": dict(variants or {}), "detail": dict(detail or {})}


def number_measure(measure_id: str, label: str, kind: str, value: float | None, n: int, *, scope: str, source: str, definition: str,
                   variants: Mapping[str, Variant] | None = None, detail: Mapping[str, object] | None = None) -> Measure:
    return {"id": measure_id, "label": label, "kind": kind, "value": value, "count": None, "n": n, "low_sample": n < LOW_SAMPLE, "scope": scope, "source": source,
            "definition": definition, "variants": dict(variants or {}), "detail": dict(detail or {})}
