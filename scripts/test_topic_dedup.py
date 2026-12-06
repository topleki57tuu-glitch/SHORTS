"""Manual sanity-check for topic dedup."""
from core.topic_dedup import is_duplicate

existing = [
    "Почему senior пишет меньше кода, чем junior",
    "Почему async в Python — не всегда быстрее",
    "Что такое vector database простыми словами",
    "Когда стоит писать тесты, а когда — нет",
    "3 декоратора Python, которые экономят часы",
]
candidates = [
    "Почему сеньор-программист пишет меньше кода",
    "Async в Python: реальная скорость",
    "Векторные базы данных за 30 секунд",
    "Как deploying на AWS Lambda работает",
    "Стоит ли писать тесты для прототипа?",
    "Декораторы Python которые экономят часы работы",
]
print(f"{'flag':6} {'candidate':<60} {'match':<40} sim")
for c in candidates:
    dup, match, sim = is_duplicate(c, existing)
    flag = "DUP" if dup else "FRESH"
    m = match[:40] if dup else ""
    print(f"{flag:6} {c[:60]:<60} {m:<40} {sim:.2f}")
