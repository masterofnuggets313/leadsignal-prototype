#!/usr/bin/env python3
"""Сравнение предсказаний пайплайна с ручной разметкой.

Запуск: python eval/evaluate.py
Разметка: eval/labels.csv (колонки company, expected_person, expected_channel, note)
Предсказания: out/contacts.csv (создаётся run.py)
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from leadgen.normalize import translit  # noqa: E402


def tokens(name: str) -> set[str]:
    return {translit(part) for part in (name or "").split() if len(part) >= 3}


def same(expected: str, predicted: str) -> bool:
    if not expected or not predicted:
        return False
    return len(tokens(expected) & tokens(predicted)) >= 2


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        print(f"нет файла: {path}")
        return []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def main() -> int:
    labels = read_csv(BASE / "eval" / "labels.csv")
    predictions = read_csv(BASE / "out" / "contacts.csv")

    if not labels:
        print("разметка пуста — заполните eval/labels.csv")
        return 1
    if not predictions:
        print("нет предсказаний — сначала запустите python run.py")
        return 1

    by_company = {(row.get("company") or "").strip().lower(): row for row in predictions}

    labeled = matched = predicted_any = 0
    rows = []
    for label in labels:
        company = (label.get("company") or "").strip()
        expected = (label.get("expected_person") or "").strip()
        prediction = by_company.get(company.lower(), {})
        got = (prediction.get("person") or "").strip()
        verdict = prediction.get("verdict", "")

        if expected:
            labeled += 1
        if got:
            predicted_any += 1
        hit = same(expected, got)
        if hit:
            matched += 1
        rows.append((company, expected or "—", got or "—", verdict or "—", "да" if hit else "нет"))

    width = max(len(r[0]) for r in rows) + 2
    print(f"{'компания'.ljust(width)} {'ожидалось':<22} {'предсказано':<22} {'вердикт':<8} совпало")
    print("-" * (width + 62))
    for company, expected, got, verdict, hit in rows:
        print(f"{company.ljust(width)} {expected:<22} {got:<22} {verdict:<8} {hit}")

    print()
    if labeled == 0:
        print("размеченных компаний нет — заполните колонку expected_person в eval/labels.csv")
        return 0

    precision = matched / predicted_any if predicted_any else 0.0
    recall = matched / labeled
    print(f"размечено:            {labeled}")
    print(f"предсказаний с ФИО:   {predicted_any}")
    print(f"precision (точность): {precision:.0%}")
    print(f"recall (полнота):     {recall:.0%}")
    print()
    print("Порог гипотезы из ТЗ: precision ≥ 60% и покрытие ≥ 50%.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
