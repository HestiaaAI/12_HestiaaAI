"""Deterministic household task drafts from a brain-dump (party / shopping needs)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from django.utils import timezone

from expenses.models import PurchaseItem
from inventory.expiry import household_today
from inventory.models import GroceryBatch
from workflows.task_workflow import workspace_assignees


_PARTY = re.compile(
    r"\b("
    r"part(?:y|ies)|guests?|hosting|get[- ]together|friends\s+over|"
    r"(?:board\s*)?game\s*night|hangout|gathering"
    r")\b",
    re.I,
)
_PREP = re.compile(r"\b(prep(?:are|ping)?|set\s*up|get\s+ready|help\s+me\s+prep)\b", re.I)
_GAME_NIGHT = re.compile(r"\b(?:board\s*games?|game\s*night)\b", re.I)
# “gotta get the kitchen … cleaned” is a chore request, not shopping.
_GET_CLEANED = re.compile(
    r"(?:gotta|got\s+to|have\s+to|need\s+to)\s+get\s+(.+?)\s+clean(?:ed|ing)?\b",
    re.I,
)
_TRASH_OUT = re.compile(
    r"(?:gotta|got\s+to|have\s+to|need\s+to|should)\s+take\s+(?:the\s+)?trash\s+out"
    r"|\btake\s+(?:out\s+)?(?:the\s+)?trash\b"
    r"|\btrash\s+is\s+full\b",
    re.I,
)
_CLEANING_SIGNAL = re.compile(
    r"\b(messy|clean(?:ed|ing)?|tidy(?:ing|ied)?|vacuum(?:ing)?|mop(?:ping)?|"
    r"take\s+(?:out\s+)?(?:the\s+)?trash|trash\s+(?:out|is\s+full))\b",
    re.I,
)
# Capture the list after common “we need to buy/get …” phrasing.
_NEED_PHRASE = re.compile(
    r"(?:"
    r"out\s+of|ran\s+out\s+of|we(?:'re|\s+are)\s+out\s+of|"
    r"(?:gotta|got\s+to|have\s+to|need\s+to)\s+(?:get|buy|grab|pick\s+up)|"
    r"(?:need(?:s|ed)?|missing|no\s+more|buy|get|grab|pick\s+up)\s+"
    r")(.+?)(?:[.!?]|$)",
    re.I,
)
_ITEM_HINTS = (
    ("trashbag", "trash bags", "Buy trash bags for cleanup."),
    ("trash bag", "trash bags", "Buy trash bags for cleanup."),
    ("garbage bag", "trash bags", "Buy trash bags for cleanup."),
    ("board game", "board games", "Pick up board games for guests."),
    ("alcohol", "alcohol", "Buy alcohol for the gathering."),
    ("beer", "beer", "Buy beer for the gathering."),
    ("wine", "wine", "Buy wine for the gathering."),
    ("food", "food / groceries", "Buy food and groceries for the gathering."),
    ("grocer", "groceries", "Buy the groceries still needed."),
    ("party cup", "party cups", "Buy party cups for drinks."),
    ("cup", "cups", "Buy cups for drinks."),
    ("plate", "plates", "Buy plates for serving."),
    ("napkin", "napkins", "Buy napkins."),
    ("drink", "drinks", "Buy drinks for guests."),
    ("ice", "ice", "Buy ice for drinks."),
)
_ROOM_HINTS = (
    ("living room", "Clean the living room", "Tidy and clean the living room."),
    ("bathroom", "Clean the bathroom", "Clean and reset the bathroom."),
    ("kitchen", "Clean the kitchen", "Clean and reset the kitchen."),
    ("bedroom", "Clean the bedroom", "Tidy and clean the bedroom."),
    ("laundry", "Clean the laundry room", "Tidy and clean the laundry room."),
)
# Drop filler tokens that are not shoppable items.
_STOPWORDS = {
    "a", "an", "the", "some", "any", "our", "my", "we", "and", "or", "to", "for",
    "tonight", "today", "tomorrow", "also", "just", "really", "please",
}
_NON_SHOPPABLE = re.compile(
    r"\b("
    r"kitchen|bathroom|living\s*room|bedroom|laundry|garage|basement|hallway|"
    r"clean(?:ed|ing)?|tidy(?:ing|ied)?|messy|vacuum|mop|"
    r"trash\s+out|take\s+.*\btrash|house|home|room"
    r")\b",
    re.I,
)


def _clean_item(raw: str) -> str:
    text = re.sub(r"\s+", " ", (raw or "").strip(" .,;:"))
    text = re.sub(r"^(and|or|the|some|any|to)\s+", "", text, flags=re.I)
    text = re.sub(r"\b(for\s+(?:the\s+)?(?:party|guests?|friends?))\b", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip(" .,;:")
    if text.casefold() in _STOPWORDS:
        return ""
    return text[:80]


def _split_items(chunk: str) -> list[str]:
    parts = re.split(r",|\band\b", chunk, flags=re.I)
    items = []
    for part in parts:
        item = _clean_item(part)
        if item and item.casefold() not in {x.casefold() for x in items}:
            items.append(item)
    return items


def _looks_like_cleaning_chunk(chunk: str) -> bool:
    return bool(re.search(r"\b(clean(?:ed|ing)?|tidy(?:ing|ied)?|vacuum|mop)\b", chunk or "", re.I))


def _is_shoppable_item(item: str) -> bool:
    text = (item or "").strip()
    if not text or _NON_SHOPPABLE.search(text):
        return False
    # Known product stems are always OK.
    lower = text.lower()
    if any(stem in lower or lower in label for stem, label, _desc in _ITEM_HINTS):
        return True
    # Reject bare chore fragments that slipped past the cleaning detector.
    if re.search(r"\b(take|trash|out|messy)\b", lower):
        return False
    return True


def _extract_needed_items(text: str) -> list[str]:
    found: list[str] = []
    for match in _NEED_PHRASE.finditer(text or ""):
        chunk = match.group(1)
        # “gotta get the kitchen … cleaned” is handled as chores, not buys.
        if _looks_like_cleaning_chunk(chunk):
            continue
        for item in _split_items(chunk):
            if not _is_shoppable_item(item):
                continue
            if item.casefold() not in {x.casefold() for x in found}:
                found.append(item)
    # Map known stems only when the dump already expressed a buy/get/out-of need.
    lower = (text or "").lower()
    has_buy_signal = bool(
        re.search(r"\bout\s+of\b|\bran\s+out\b|\bbuy\b|\bgrab\b|\bpick\s+up\b", lower)
        or (re.search(r"\bgotta\s+get\b|\bneed\s+to\s+get\b", lower) and not _GET_CLEANED.search(text or ""))
    )
    if has_buy_signal or found:
        for stem, label, _desc in _ITEM_HINTS:
            if stem not in lower:
                continue
            if any(stem in item.lower() or label in item.lower() for item in found):
                continue
            # “take the trash out” is a chore; only map bags when bags were mentioned.
            if "trash" in stem and "bag" not in lower:
                continue
            found.append(label)
    return found[:8]


def _room_chore(raw: str, assignee, due_at):
    lower = (raw or "").lower().replace("-", " ")
    for stem, title, description in _ROOM_HINTS:
        if stem in lower or lower in stem:
            return _task(title, "CHORE", "HIGH", description, assignee=assignee, due_at=due_at)
    label = _clean_item(raw)
    if not label:
        return None
    return _task(
        f"Clean the {label}"[:200],
        "CHORE",
        "HIGH",
        f"Clean and tidy the {label}.",
        assignee=assignee,
        due_at=due_at,
    )


def _extract_cleaning_chores(text: str, members, due, cursor):
    """Turn messy-house / get-rooms-cleaned / trash-out dumps into chores."""
    tasks = []
    seen = set()
    if not _CLEANING_SIGNAL.search(text or "") and not _GET_CLEANED.search(text or ""):
        return tasks, cursor

    for match in _GET_CLEANED.finditer(text or ""):
        for part in _split_items(match.group(1)):
            assignee, cursor = _next_assignee(members, cursor)
            chore = _room_chore(part, assignee, due)
            if chore is None:
                continue
            key = chore["title"].casefold()
            if key in seen:
                continue
            seen.add(key)
            tasks.append(chore)

    # Mentioned rooms in a cleaning dump still become chores even without the
    # exact “get … cleaned” phrasing.
    if _CLEANING_SIGNAL.search(text or ""):
        lower = text.lower()
        for stem, title, description in _ROOM_HINTS:
            if stem not in lower:
                continue
            if title.casefold() in seen:
                continue
            assignee, cursor = _next_assignee(members, cursor)
            tasks.append(_task(title, "CHORE", "HIGH", description, assignee=assignee, due_at=due))
            seen.add(title.casefold())

    if _TRASH_OUT.search(text or "") and "take out the trash" not in seen:
        assignee, cursor = _next_assignee(members, cursor)
        tasks.append(
            _task(
                "Take out the trash",
                "CHORE",
                "HIGH",
                "Empty household trash and take the bags out.",
                assignee=assignee,
                due_at=due,
            )
        )
    return tasks, cursor


def _task(title, task_type, priority, description, *, assignee=None, due_at=None):
    row = {
        "title": title[:200],
        "task_type": task_type,
        "priority": priority,
        "description": description[:2000],
    }
    if assignee is not None:
        row["assignee"] = assignee
    if due_at is not None:
        row["due_at"] = due_at
    return row


def _next_assignee(members, index):
    if not members:
        return None, index
    return members[index % len(members)], index + 1


def _evening_due(day):
    return timezone.make_aware(datetime.combine(day, datetime.min.time()).replace(hour=18))


def _known_item_task(item: str, assignee, due_at):
    lower = item.lower().replace("-", " ")
    # Longer stems first so "party cup" wins over "cup".
    for stem, label, description in _ITEM_HINTS:
        if stem in lower or lower in label:
            return _task(f"Buy {label}", "SHOPPING", "HIGH", description, assignee=assignee, due_at=due_at)
    return _task(
        f"Buy {item}",
        "SHOPPING",
        "HIGH",
        f"Pick up {item} for the gathering.",
        assignee=assignee,
        due_at=due_at,
    )


def _matches_needed(name: str, needed: list[str]) -> bool:
    needle = name.casefold()
    return any(n.casefold() in needle or needle in n.casefold() for n in needed)


def plan_from_brain_dump(text: str, membership=None) -> list[dict]:
    """
    Build reviewable task drafts from natural language.

    Household shopping/expiry rows are only attached when they match items the
    person actually mentioned — never as unrelated fillers.
    """
    text = (text or "").strip()
    if not text:
        return []

    party = bool(_PARTY.search(text))
    prep = bool(_PREP.search(text))
    game_night = bool(_GAME_NIGHT.search(text))
    needed = _extract_needed_items(text)
    cleaning = bool(_CLEANING_SIGNAL.search(text) or _GET_CLEANED.search(text))
    if not party and not needed and not cleaning and not (prep and game_night):
        return []
    # "Hosting a board game night / help me prep" counts as a gathering even
    # when the dump never says "party".
    if game_night and (prep or party or re.search(r"\bhosting\b", text, re.I)):
        party = True

    members = list(workspace_assignees(membership.workspace)) if membership else []
    today = household_today(membership.workspace) if membership else timezone.localdate()
    due = _evening_due(today)
    tasks = []
    cursor = 0

    chore_tasks, cursor = _extract_cleaning_chores(text, members, due, cursor)
    tasks.extend(chore_tasks)

    if party:
        assignee, cursor = _next_assignee(members, cursor)
        prep_title = "Prep the space for game night" if game_night else "Prep the space for guests"
        prep_desc = (
            "Tidy the play area and set seating before people arrive."
            if game_night
            else "Tidy common areas and set up before guests arrive."
        )
        tasks.append(
            _task(
                prep_title,
                "CHORE",
                "HIGH",
                prep_desc,
                assignee=assignee,
                due_at=due,
            )
        )
        if game_night:
            assignee, cursor = _next_assignee(members, cursor)
            tasks.append(
                _task(
                    "Set out board games",
                    "CHORE",
                    "HIGH",
                    "Gather the board games and rules so guests can start playing.",
                    assignee=assignee,
                    due_at=due,
                )
            )
        assignee, cursor = _next_assignee(members, cursor)
        tasks.append(
            _task(
                "Plan post-party cleanup",
                "CHORE",
                "MEDIUM",
                "Empty trash, wipe surfaces, and put leftovers away after guests leave.",
                assignee=assignee,
                due_at=due + timedelta(hours=6),
            )
        )

    for item in needed:
        assignee, cursor = _next_assignee(members, cursor)
        tasks.append(_known_item_task(item, assignee, due))

    if membership is not None and needed:
        existing = {t["title"].casefold() for t in tasks}
        open_items = PurchaseItem.objects.filter(
            workspace=membership.workspace,
            state="open",
            scope="household",
        ).order_by("-created_at")[:12]
        for row in open_items:
            if not _matches_needed(row.name, needed):
                continue
            title = f"Buy {row.name}"
            if title.casefold() in existing:
                continue
            assignee, cursor = _next_assignee(members, cursor)
            tasks.append(
                _task(
                    title,
                    "SHOPPING",
                    "HIGH",
                    f"Already on the household shopping list (×{row.total_units}).",
                    assignee=assignee,
                    due_at=due,
                )
            )
            existing.add(title.casefold())

        # Only surface expiring stock when the dump asked for food/groceries.
        if any("food" in n.lower() or "grocer" in n.lower() for n in needed):
            soon = list(
                GroceryBatch.objects.filter(
                    workspace=membership.workspace,
                    state=GroceryBatch.State.ACTIVE,
                    expires_on__lte=today + timedelta(days=3),
                    expires_on__gte=today,
                ).order_by("expires_on")[:4]
            )
            if soon:
                names = ", ".join(batch.name for batch in soon)
                title = f"Use soon: {names}"[:200]
                if title.casefold() not in existing:
                    assignee, cursor = _next_assignee(members, cursor)
                    tasks.append(
                        _task(
                            title,
                            "CHORE",
                            "MEDIUM",
                            "Cook or serve items that expire within a few days so nothing is wasted.",
                            assignee=assignee,
                            due_at=due,
                        )
                    )

    seen = set()
    unique = []
    for task in tasks:
        key = task["title"].casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(task)
    return unique[:12]


def has_planning_signals(text: str) -> bool:
    text = text or ""
    return bool(
        _PARTY.search(text)
        or _NEED_PHRASE.search(text)
        or _CLEANING_SIGNAL.search(text)
        or _GET_CLEANED.search(text)
        or (_PREP.search(text) and _GAME_NIGHT.search(text))
        or re.search(r"\bout\s+of\b|\bgotta\s+get\b|\bneed\s+to\s+get\b", text, re.I)
    )
