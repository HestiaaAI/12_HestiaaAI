"""Question-only household intent classification (no household rows in the model)."""

from __future__ import annotations

import logging
import re
import sys
from functools import lru_cache

from inventory.models import GroceryBatch


INTENT_CHORES = "chores_today"
INTENT_GROCERIES = "groceries_soon"
INTENT_STOCK = "grocery_stock"
INTENT_BALANCES = "balances"
INTENT_EVENTS = "events_week"
INTENT_SHOPPING = "shopping_list"
INTENT_PLAN = "plan_tasks"
INTENT_RULES = "house_rules"
INTENT_HANDBOOK = "handbook"
INTENT_AMBIGUOUS = "ambiguous"

LIVE_INTENTS = (
    INTENT_CHORES,
    INTENT_GROCERIES,
    INTENT_STOCK,
    INTENT_BALANCES,
    INTENT_EVENTS,
    INTENT_SHOPPING,
    INTENT_PLAN,
)

logger = logging.getLogger(__name__)

# Topic meaning, not sentence templates. A question can use any wording.
_CUES = {
    INTENT_CHORES: (
        ("chore", 4),
        ("chores", 4),
        ("housework", 4),
        ("task", 3),
        ("tasks", 3),
        ("assigned", 3),
        ("cleaning", 3),
        ("clean", 2),
        ("mop", 3),
        ("sweep", 3),
        ("dishes", 2),
        ("trash", 1),
        ("due today", 3),
        ("need to do", 3),
        ("have to do", 3),
        ("supposed to", 3),
        ("my turn", 3),
        ("my week", 4),
        ("whose week", 4),
        ("chore wheel", 5),
        ("recycling", 3),
        ("on my plate", 2),
    ),
    INTENT_GROCERIES: (
        ("expire", 5),
        ("expires", 5),
        ("expiring", 5),
        ("expiry", 5),
        ("spoil", 5),
        ("spoiling", 5),
        ("going bad", 5),
        ("go off", 5),
        ("use soon", 5),
        ("use first", 4),
        ("eat first", 4),
        ("stale", 4),
        ("rotten", 4),
        ("groceries", 2),
        ("grocery", 2),
    ),
    INTENT_STOCK: (
        ("in stock", 5),
        ("inventory", 4),
        ("leftover", 4),
        ("leftovers", 4),
        ("any left", 4),
        ("still have", 3),
        ("got any", 4),
        ("do we have", 3),
        ("dont we have", 5),
        ("do we not", 5),
        ("are we out", 5),
        ("have we", 3),
        ("is there", 2),
        ("are there", 2),
        ("fridge", 2),
        ("refrigerator", 2),
        ("pantry", 2),
        ("freezer", 2),
    ),
    INTENT_BALANCES: (
        ("owe", 5),
        ("owes", 5),
        ("owed", 5),
        ("debt", 4),
        ("debts", 4),
        ("balance", 4),
        ("balances", 4),
        ("settle", 4),
        ("settlement", 4),
        ("venmo", 4),
        ("reimburse", 4),
        ("need to pay", 4),
        ("who paid", 3),
        ("my share", 3),
        ("pending payment", 4),
        ("pending payments", 4),
    ),
    INTENT_EVENTS: (
        ("calendar", 4),
        ("this week", 3),
        ("coming up", 4),
        ("event", 4),
        ("events", 4),
        ("happening", 2),
        ("bills", 3),
        ("bill", 2),
        ("recurring", 4),
        ("due this week", 4),
    ),
    INTENT_SHOPPING: (
        ("shopping list", 6),
        ("purchase list", 5),
        ("to buy", 4),
        ("to-buy", 4),
        ("need to buy", 5),
        ("should we buy", 5),
        ("pick up", 3),
        ("shopping", 3),
        ("birthday", 2),
    ),
    INTENT_PLAN: (
        ("brain dump", 6),
        ("help me plan", 6),
        ("organize my tasks", 5),
        ("make tasks", 4),
        ("assign tasks", 4),
        ("party", 5),
        ("parties", 5),
        ("friends are coming", 5),
        ("guests are coming", 5),
        ("coming over", 4),
        ("hosting", 3),
        ("prep for", 3),
    ),
    INTENT_RULES: (
        ("house rules", 6),
        ("household rules", 6),
        ("guest rules", 5),
        ("handbook", 5),
        ("how do we", 3),
        ("where do we keep", 5),
        ("where should we keep", 5),
    ),
    INTENT_HANDBOOK: (
        ("drill", 4),
        ("cordless", 3),
        ("where is the", 2),
        ("where does the", 2),
    ),
}

_PRESENCE_CUES = (
    "have",
    "got",
    "leftover",
    "leftovers",
    "stock",
    "inventory",
    "remaining",
    "around",
    "fridge",
    "pantry",
    "freezer",
    "left",
)
_STOCK_STOPWORDS = frozenset(
    """
    a an the any some we our us i you they do did does have has had got get
    is are was were be been being there here still leftover leftovers stock
    inventory in on at of to for from with about around fridge refrigerator
    pantry freezer kitchen house household currently today anymore right now
    please hey so like what which who whom whose when where why how much many
    this that these those food grocery groceries item items eat cook use soon
    expire expires expiring leftover left remaining need should would can could
    maybe just also too not dont don't weve we've out mind finish missing
    already through going gone went last looking sad stuck thing things bought
    right anyone wait waiting forget forgot handle crash tonight before weekend
    using used grab grabbing over done empty finished sour good bad carton
    another someone
    """.split()
)
_NONFOOD_LEFTOVER = frozenset(
    """
    money account rent venmo paypal cash card bill bills debt pay paid payment
    takeout dinner lunch breakfast uber lyft target store shop
    """.split()
)
_PROTOTYPES = {
    INTENT_CHORES: (
        "What chores do I have due today?",
        "Anything I need to clean today?",
        "What's on my housework list?",
        "Did anyone assign me tasks?",
        "What am I supposed to do around the house today?",
        "Is it my turn to clean?",
        "What's still on me before bed?",
        "What am I on the hook for today?",
        "Did anyone put me down for bathroom duty?",
        "Is it my week for the kitchen?",
        "Whose week is the kitchen?",
        "Did anyone take out the recycling yet?",
    ),
    INTENT_GROCERIES: (
        "Which groceries should we use soon?",
        "What food is going bad?",
        "Anything expiring in the fridge?",
        "What should I cook first before it spoils?",
        "What's about to go off?",
    ),
    INTENT_STOCK: (
        "Do we have apples?",
        "Any milk left?",
        "Got eggs?",
        "Is there yogurt in the fridge?",
        "What's in the pantry?",
        "Any apples around?",
        "Can I use the leftover rice?",
        "Don't we have milk?",
        "Do we not have apples?",
        "Are we out of eggs?",
        "Mind if I finish the cereal?",
        "Can I use up the cereal?",
        "We bought yogurt, right?",
    ),
    INTENT_BALANCES: (
        "What do I owe, and to whom?",
        "Who do I need to pay?",
        "Am I owed money?",
        "What's my balance with roommates?",
        "Any pending Venmo?",
        "Who owes whom?",
        "Am I in the hole with anyone?",
        "Did anyone cover me for takeout?",
        "Who fronted last night's dinner?",
        "Has my half been squared away?",
    ),
    INTENT_EVENTS: (
        "What household events are happening this week?",
        "What's on the calendar?",
        "Any bills coming up?",
        "What's due this week?",
        "What events are coming up?",
        "Any money leaving the account soon?",
        "What household payments go out soon?",
    ),
    INTENT_SHOPPING: (
        "What's on the shopping list?",
        "What do we need to buy?",
        "Anything we should pick up?",
        "What's left to purchase?",
        "What are we missing from Target?",
        "What are we missing from the store?",
        "Anything we still need from the shop?",
    ),
    INTENT_PLAN: (
        "Friends are coming over, help me prep",
        "Brain dump before I forget",
        "There's a party tonight and we're out of cups",
        "Help me organize these tasks",
        "Hosting a board game night, help me prep",
    ),
    INTENT_RULES: (
        "What are our house rules?",
        "How do we handle guests?",
        "Where should we keep shared tools?",
    ),
    INTENT_HANDBOOK: (
        "Where does the shared cordless drill normally live?",
        "Where is the drill?",
        "How do we take out recycling according to the handbook?",
    ),
}


def normalize_question(question: str) -> str:
    text = (question or "").strip().lower()
    for mark in ("'", "'", "'", "`"):
        text = text.replace(mark, "")
    return re.sub(r"\s+", " ", text).strip()


def _has_cue(text: str, cue: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(cue) + r"(?![a-z0-9])", text) is not None


def cue_scores(question: str) -> dict[str, float]:
    text = normalize_question(question)
    scores = {intent: 0.0 for intent in _CUES}
    if not text:
        return scores
    for intent, cues in _CUES.items():
        scores[intent] = float(sum(weight for cue, weight in cues if _has_cue(text, cue)))

    leftover = stock_item_name(text)
    leftover_looks_like_food = leftover and not any(
        token in _NONFOOD_LEFTOVER for token in leftover.split()
    )
    if leftover_looks_like_food and any(_has_cue(text, cue) for cue in _PRESENCE_CUES):
        scores[INTENT_STOCK] += 3
    if leftover_looks_like_food and scores[INTENT_STOCK] == 0 and scores[INTENT_GROCERIES] == 0:
        # Bare food mention with a presence vibe still counts as stock.
        if any(token in text.split() for token in ("any", "got", "have", "left")):
            scores[INTENT_STOCK] += 3
    return scores


def stock_item_name(question: str, known_names=()) -> str:
    """Find the food being asked about from wording, not a fixed sentence shape."""
    text = normalize_question(question)
    named = [name for name in known_names if name and normalize_question(name) in text]
    if named:
        return max(named, key=lambda name: len(normalize_question(name)))
    keep = [
        token
        for token in re.findall(r"[a-z][a-z-]*", text)
        if token not in _STOCK_STOPWORDS and len(token) > 2
    ]
    if len(keep) > 2:
        keep = keep[-2:]
    return " ".join(keep)


def stock_storage(question: str):
    text = normalize_question(question)
    if "freezer" in text:
        return GroceryBatch.Storage.FREEZER
    if "pantry" in text:
        return GroceryBatch.Storage.PANTRY
    if "fridge" in text or "refrigerator" in text:
        return GroceryBatch.Storage.FRIDGE
    return None


def embeddings_enabled() -> bool:
    from django.conf import settings

    if "test" in sys.argv and not getattr(settings, "HESTIA_ASK_INTENT_EMBEDDINGS_IN_TESTS", False):
        return False
    use_local_models = getattr(settings, "HESTIA_ASK_GENERATOR", "local") != "groq"
    return bool(getattr(settings, "HESTIA_ASK_INTENT_EMBEDDINGS", use_local_models))


@lru_cache(maxsize=1)
def _prototype_index():
    import torch
    from transformers import AutoModel, AutoTokenizer

    from workflows.services.ask_hestia import EMBEDDER, _encode

    tokenizer = AutoTokenizer.from_pretrained(EMBEDDER)
    model = AutoModel.from_pretrained(EMBEDDER, use_safetensors=True).eval()
    labels = []
    texts = []
    for intent, examples in _PROTOTYPES.items():
        for example in examples:
            labels.append(intent)
            texts.append(example)
    vectors = torch.cat([_encode(tokenizer, model, texts[start : start + 8]) for start in range(0, len(texts), 8)])
    return labels, vectors, tokenizer, model


def embedding_scores(question: str) -> dict[str, float] | None:
    """Nearest-prototype scores. Question text only — never household records."""
    if not embeddings_enabled():
        return None
    try:
        labels, vectors, tokenizer, model = _prototype_index()
        from workflows.services.ask_hestia import _encode

        query = _encode(tokenizer, model, [normalize_question(question)])[0]
        similarities = (vectors @ query).tolist()
        best = {}
        for label, score in zip(labels, similarities):
            if score > best.get(label, float("-inf")):
                best[label] = float(score)
        return best
    except Exception:
        logger.exception("Ask Hestia intent embeddings unavailable; using lexical cues")
        return None


def _pick(scores: dict[str, float], min_score: float, margin: float) -> str:
    ranked = sorted(
        ((intent, score) for intent, score in scores.items() if score > 0),
        key=lambda item: item[1],
        reverse=True,
    )
    if not ranked or ranked[0][1] < min_score:
        return INTENT_HANDBOOK
    top_intent, top_score = ranked[0]
    rivals = [item for item in ranked[1:] if item[0] in LIVE_INTENTS or item[0] == INTENT_RULES]
    if (
        top_intent in LIVE_INTENTS
        and rivals
        and rivals[0][0] in LIVE_INTENTS
        and top_score - rivals[0][1] < margin
        and rivals[0][1] >= min_score
    ):
        return INTENT_AMBIGUOUS
    return top_intent


_QUESTION_SPLIT = re.compile(
    r"[?]+|"
    r"\s+and\s+(?=what\b|what'?s\b|which\b|who\b|where\b|when\b|"
    r"do\b|does\b|did\b|is\b|are\b|any\b|got\b)|"
    r",\s+(?=what\b|what'?s\b|which\b|who\b|do\b|does\b|is\b|are\b|any\b)",
    re.I,
)


def question_clauses(question: str) -> list[str]:
    """Split a compound question into clauses. No extra model call."""
    raw = (question or "").strip()
    if not raw:
        return []
    parts = [re.sub(r"\s+", " ", part).strip(" ,") for part in _QUESTION_SPLIT.split(raw)]
    parts = [part for part in parts if len(part) >= 6]
    return parts if len(parts) >= 2 else [raw]


def _combined_intent_scores(question: str) -> tuple[dict[str, float], bool]:
    """Blend cues with MiniLM. Empty cue lists keep the embedding score as-is."""
    cues = cue_scores(question)
    embeds = embedding_scores(question)
    if not embeds:
        return cues, False
    max_cue = max(cues.values())
    combined = {}
    for intent in set(cues) | set(embeds):
        embed = embeds.get(intent, 0.0)
        cue = cues.get(intent, 0.0)
        if max_cue <= 0:
            combined[intent] = embed
        else:
            combined[intent] = 0.35 * (cue / max_cue) + 0.65 * embed
    return combined, True


def ranked_live_intents(question: str) -> list[tuple[str, float]]:
    """Live household topics scored high enough to answer."""
    scores, used_embeds = _combined_intent_scores(question)
    min_score = 0.34 if used_embeds else 2.0
    return sorted(
        ((intent, score) for intent, score in scores.items() if intent in LIVE_INTENTS and score >= min_score),
        key=lambda item: item[1],
        reverse=True,
    )


def intents_to_answer(question: str) -> list[tuple[str, str]]:
    """
    One or two (clause, intent) pairs for a free-form question.

    Compound questions are split on a second question word. A single clause
    that hits two live topics (chores and balances) answers both instead of
    refusing as ambiguous. Three-way ties stay ambiguous.
    """
    text = (question or "").strip()
    if not normalize_question(text):
        return [(text, INTENT_HANDBOOK)]

    clauses = question_clauses(text)
    if len(clauses) >= 2:
        parts: list[tuple[str, str]] = []
        seen: set[str] = set()
        for clause in clauses:
            intent = classify_intent(clause)
            if intent in LIVE_INTENTS and intent not in seen:
                parts.append((clause, intent))
                seen.add(intent)
            elif intent == INTENT_AMBIGUOUS:
                for live, _score in ranked_live_intents(clause)[:2]:
                    if live not in seen:
                        parts.append((clause, live))
                        seen.add(live)
        if parts:
            return parts[:2]
        return [(text, classify_intent(text))]

    intent = classify_intent(text)
    explicit = _explicit_live_intents(text)
    if len(explicit) >= 3:
        return [(text, INTENT_AMBIGUOUS)]
    if len(explicit) == 2:
        return [(text, explicit[0]), (text, explicit[1])]
    if intent == INTENT_AMBIGUOUS:
        ranked = ranked_live_intents(text)
        if len(ranked) >= 3:
            return [(text, INTENT_AMBIGUOUS)]
        if len(ranked) == 2:
            return [(text, ranked[0][0]), (text, ranked[1][0])]
    return [(text, intent)]


def _explicit_cue_score(question: str, intent: str) -> float:
    text = normalize_question(question)
    return float(sum(weight for cue, weight in _CUES.get(intent, ()) if _has_cue(text, cue)))


def _explicit_live_intents(question: str) -> list[str]:
    scored = [
        (intent, _explicit_cue_score(question, intent))
        for intent in LIVE_INTENTS
    ]
    scored.sort(key=lambda item: item[1], reverse=True)
    return [intent for intent, score in scored if score >= 2.0]


def classify_intent(question: str) -> str:
    """
    Map free-form wording onto one household topic.

    Uses lexical topic cues always, and MiniLM nearest-prototype scores when
    available. The classifier sees only the question, never household rows.
    """
    if not normalize_question(question):
        return INTENT_HANDBOOK

    scores, used_embeds = _combined_intent_scores(question)
    if used_embeds:
        return _pick(scores, min_score=0.34, margin=0.05)

    # Planning dumps win over overlapping grocery/chore words.
    if scores[INTENT_PLAN] >= 5 and scores[INTENT_PLAN] >= max(
        scores[INTENT_STOCK], scores[INTENT_CHORES], scores[INTENT_SHOPPING]
    ):
        return INTENT_PLAN
    return _pick(scores, min_score=2.0, margin=1.5)
