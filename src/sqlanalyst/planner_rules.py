"""A deterministic planner: no model, no network, same answer every time.

It is the baseline the LLM planner is compared against and the planner the CI evaluation runs. Its most
important behaviour is refusing: after every recognised phrase is removed, any content word that is left
over is something the catalog does not cover, so the question is refused instead of half-answered.
"""

from __future__ import annotations

import re
from datetime import date

from . import timeparse
from .plan import Filter, PlanDecision
from .semantic import DIMENSIONS, METRICS, Catalog

# Function words and generic question vocabulary. Deliberately general English: nothing here names a
# business concept, so an unknown concept ("margin", "inventory") always survives to the leftover check.
STOPWORDS = frozenset(
    """a an the of in on for to from by per each and or with our we us my me i you your show give list tell
    display get got did do does doing done had has have having how many much total number count which who what
    whats is are was were be been being it its that this these those all any some during over across at as
    than then vs versus compare compared comparison between against break down breakdown broken split amount
    value values sum figure figures please can could would want need see know report look like so far make
    made sell sold bought buy purchased ordered placed came come up out only just also about there their them
    whole entire full current currently generated generate period date dates time times data numbers stats statistics
    """.split()
)
NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "twenty": 20,
}
DESC_WORDS = ("most", "highest", "largest", "biggest", "best", "top", "greatest", "max", "maximum", "leading")
ASC_WORDS = ("least", "lowest", "fewest", "smallest", "worst", "bottom", "min", "minimum", "weakest")
GRAINS = {
    "day": r"daily|per day|by day|each day|day by day|day over day",
    "week": r"weekly|per week|by week|each week|week by week|week over week",
    "month": r"monthly|per month|by month|each month|month by month|month over month",
    "quarter": r"quarterly|per quarter|by quarter|each quarter|quarter by quarter|quarter over quarter",
    "year": r"yearly|annually|annual|per year|by year|each year|year by year|year over year",
}
TREND = r"\btrends?\b|\bover time\b|\btrending\b"
# Nouns that name the entity a filter value belongs to ("coffee products", "enterprise customers").
ENTITY_NOUNS = {
    "category": ("products", "product", "items", "item", "category"),
    "product": ("units", "unit", "products", "product"),
    "region": ("region",),
    "channel": ("channel", "sales"),
    "segment": ("customers", "customer", "accounts", "account", "segment"),
}
WEAK_METRIC_SYNONYMS = {"customers", "order"}


def _normalise(question: str) -> str:
    t = question.lower().replace("’", "'")
    t = re.sub(r"'s\b", "", t)
    t = re.sub(r"[^\w\s'-]", " ", t)
    t = t.replace("'", "")
    return re.sub(r"\s+", " ", t).strip()


def _cut(text: str, m: re.Match[str]) -> str:
    return (text[: m.start()] + " " + text[m.end() :]).strip()


def _phrase_re(phrase: str) -> str:
    return r"(?<![\w-])" + re.escape(phrase).replace(r"\ ", r"\s+") + r"(?![\w-])"


def plan_question(
    question: str, catalog: Catalog, *, use_synonyms: bool = True, refuse_leftovers: bool = True
) -> PlanDecision:
    """Plan a question. The two flags exist for the evaluation's ablations."""
    text = _normalise(question)
    as_of = date.fromisoformat(catalog.as_of)

    time_range, text = timeparse.parse(text, as_of)
    if time_range and time_range.future:
        return PlanDecision(
            answerable=False,
            unknown_terms=[time_range.text],
            reason="The data ends on the as-of date; forecasts and future periods are not supported.",
        )

    grain = None
    for g, pattern in GRAINS.items():
        m = re.search(rf"\b(?:{pattern})\b", text)
        if m:
            grain, text = g, _cut(text, m)
            break
    m = re.search(TREND, text)
    if m:
        text = _cut(text, m)
        grain = grain or "month"

    order = None
    limit = None
    m = re.search(rf"\b(top|bottom|best|worst|which|what)\s+(\d+|{'|'.join(NUMBER_WORDS)})\b", text)
    if m:
        limit = int(m[2]) if m[2].isdigit() else NUMBER_WORDS[m[2]]
        if m[1] in ("top", "best"):
            order = "desc"
        elif m[1] in ("bottom", "worst"):
            order = "asc"
        text = _cut(text, m)
    for words, direction in ((DESC_WORDS, "desc"), (ASC_WORDS, "asc")):
        m = re.search(rf"\b(?:{'|'.join(words)})\b", text)
        if m:
            order = order or direction
            text = _cut(text, m)
    singular_which = re.search(r"\b(which|what)\b", text) is not None
    if re.search(r"\brank(?:ed|ing)?\b", text):
        text = re.sub(r"\brank(?:ed|ing)?\b", " ", text)
        order = order or "desc"

    # Filter values: longest phrases first, so "tea infuser" beats "tea".
    filters: dict[str, list[str]] = {}
    absorbed: set[str] = set()
    lookup = catalog.value_lookup()
    if not use_synonyms:
        lookup = {k: v for k, v in lookup.items() if k == v[1].lower()}
    for phrase in sorted(lookup, key=len, reverse=True):
        dim, value = lookup[phrase]
        nouns = "|".join(ENTITY_NOUNS.get(dim, ()))
        pattern = _phrase_re(phrase) + (rf"(?:\s+(?P<noun>{nouns}))?" if nouns else "") + r"(?![\w-])"
        while (m := re.search(pattern, text)) is not None:
            if value not in filters.setdefault(dim, []):
                filters[dim].append(value)
            if nouns and m.group("noun"):
                absorbed.add(m.group("noun"))
            text = _cut(text, m)
    plural = {p + "s": v for p, v in lookup.items() if v[0] in ("category", "product") and not p.endswith("s")}
    for phrase in sorted(plural, key=len, reverse=True):
        while (m := re.search(_phrase_re(phrase), text)) is not None:
            dim, value = plural[phrase]
            if value not in filters.setdefault(dim, []):
                filters[dim].append(value)
            text = _cut(text, m)

    # Metrics: longest synonym first; weak synonyms only count when nothing stronger matched.
    found: list[tuple[int, str, bool]] = []
    synonyms = [(s, m.name) for m in METRICS.values() for s in (m.synonyms if use_synonyms else (m.name,))]
    for phrase, name in sorted(synonyms, key=lambda x: len(x[0]), reverse=True):
        while (mm := re.search(_phrase_re(phrase), text)) is not None:
            found.append((mm.start(), name, phrase in WEAK_METRIC_SYNONYMS))
            text = _cut(text, mm)
    strong = [f for f in found if not f[2]]
    chosen = sorted(strong or found)
    metrics: list[str] = []
    for _pos, name, _weak in chosen:
        if name not in metrics:
            metrics.append(name)
    if not metrics and "customers" in absorbed:
        metrics = ["active_customers"]

    # Dimensions to group by.
    group_by: list[tuple[int, str]] = []
    dim_syn = [(s, d.name) for d in DIMENSIONS.values() for s in (d.synonyms if use_synonyms else (d.name,))]
    for phrase, name in sorted(dim_syn, key=lambda x: len(x[0]), reverse=True):
        while (mm := re.search(_phrase_re(phrase), text)) is not None:
            if name not in [g[1] for g in group_by]:
                group_by.append((mm.start(), name))
            text = _cut(text, mm)
    dims = [name for _pos, name in sorted(group_by)]
    for dim, values in filters.items():
        if len(values) > 1 and dim not in dims:
            dims.append(dim)

    leftovers = [w for w in text.split() if w not in STOPWORDS and not w.isdigit() and len(w) > 1]
    if refuse_leftovers and leftovers:
        return PlanDecision(
            answerable=False,
            unknown_terms=leftovers,
            reason="The question mentions "
            + ", ".join(f"'{w}'" for w in leftovers)
            + ", which the warehouse has no data for.",
        )
    if not metrics:
        return PlanDecision(
            answerable=False, reason="No measurable quantity (such as revenue or orders) was asked for."
        )

    if order and limit is None and dims:
        limit = 1 if singular_which else None
    if limit and not order:
        order = "desc"
    return PlanDecision(
        answerable=True,
        metrics=metrics,
        group_by=dims,
        time_grain=grain,  # type: ignore[arg-type]
        filters=[Filter(dimension=d, values=v) for d, v in filters.items()],
        start=time_range.start if time_range else None,
        end=time_range.end if time_range else None,
        order=order,  # type: ignore[arg-type]
        limit=limit,
    )
