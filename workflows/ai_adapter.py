"""Task-draft generation and form-backed validation."""
import re

from django.conf import settings

from .ai_forms import MAX_TASKS, ReviewTaskForm
from .services.brain_dump import clause_is_cancelled, concern_units, split_shopping_title
from .services.brain_dump_plan import has_planning_signals, plan_from_brain_dump
from .task_workflow import workspace_assignees

_STOP = {
    "the", "and", "are", "our", "for", "with", "that", "this", "from", "have",
    "gotta", "need", "needs", "over", "coming", "tonight", "today", "we", "to",
    "get", "buy", "grab", "pick", "a", "an", "of", "out", "my", "your",
    "task", "tasks", "chore", "chores", "item", "items", "please", "just",
    "also", "then", "them", "they", "you", "can", "will", "would", "should",
    "into", "about", "before", "after", "make", "made",
}
_ACTION = {
    "buy", "clean", "prep", "prepare", "take", "check", "replace", "book",
    "pay", "plan", "set", "tidy", "empty", "pick", "purchase", "organize",
    "grab", "get", "remind", "email", "call", "fix", "repair", "wash",
    "plunge", "unclog", "put", "clear", "venmo", "deliver", "home",
}
_TYPE_RANK = {
    "APPOINTMENT": 6,
    "MAINTENANCE": 5,
    "DEADLINE": 4,
    "SHOPPING": 4,
    "ERRAND": 3,
    "CHORE": 2,
    "OTHER": 1,
}
_RECIPIENT_ONLY = re.compile(
    r"\b(?:text|email|call|message|ping|venmo|pay|reimburse)\s+",
    re.I,
)
_LIST_TITLE = re.compile(r",|\band\b", re.I)
_BUY_SIGNAL = re.compile(
    r"\bout\s+of\b|\bran\s+out\b|\bbuy\b|\bgrab\b|\bpick\s+up\b|"
    r"\bgotta\s+get\b(?![^.?!]*\bclean)|"
    r"\bneed\s+to\s+get\b(?![^.?!]*\bclean)",
    re.I,
)
_ROOM_BUY = re.compile(
    r"\b(kitchen|bathroom|living\s*room|bedroom|laundry|garage|basement|hallway|house|home)\b",
    re.I,
)


class SuggestionsUnavailable(Exception):
    pass


def _serialize_for_review(tasks):
    """Normalize planner/model rows into ReviewTaskForm-valid dicts (no Membership objects)."""
    validated = []
    for task in tasks:
        keys = ("title", "task_type", "priority", "description")
        if not isinstance(task, dict) or any(not isinstance(task.get(key), str) for key in keys):
            raise SuggestionsUnavailable()
        form = ReviewTaskForm({key: task[key] for key in keys})
        if not form.is_valid():
            raise SuggestionsUnavailable()
        row = {key: form.cleaned_data[key] for key in keys}
        assignee = task.get("assignee")
        if assignee is not None:
            row["assignee"] = getattr(assignee, "pk", assignee)
        due_at = task.get("due_at")
        if due_at is not None:
            row["due_at"] = due_at
        validated.append(row)
        if len(validated) >= MAX_TASKS:
            break
    return validated


def _member_name_aliases(member):
    """Collect display/username tokens that can identify a household member."""
    aliases = set()
    candidates = [
        getattr(member, "display_name", "") or "",
        getattr(getattr(member, "user", None), "username", "") or "",
        getattr(getattr(member, "user", None), "first_name", "") or "",
    ]
    for raw in candidates:
        cleaned = re.sub(r"\s+", " ", str(raw)).strip()
        if len(cleaned) < 2:
            continue
        aliases.add(cleaned.casefold())
        first = cleaned.split(" ", 1)[0]
        if len(first) >= 2:
            aliases.add(first.casefold())
    return aliases


def _alias_index(members):
    """Map lowercased aliases to memberships; longer aliases win on overlap."""
    index = {}
    for member in members:
        for alias in _member_name_aliases(member):
            # Prefer longer/more specific aliases when two members collide.
            previous = index.get(alias)
            if previous is None or len(alias) > len(next(iter(_member_name_aliases(previous)))):
                index[alias] = member
    return index


def _members_mentioned(blob, alias_index):
    text = (blob or "").casefold()
    found = []
    for alias, member in sorted(alias_index.items(), key=lambda item: -len(item[0])):
        if not re.search(rf"\b{re.escape(alias)}\b", text):
            continue
        if member not in found:
            found.append(member)
    return found


def _is_recipient_only(blob, alias):
    """True when the name is a pay/message recipient, not the person doing the work."""
    if not blob or not alias:
        return False
    escaped = re.escape(alias)
    if not re.search(rf"{_RECIPIENT_ONLY.pattern}{escaped}\b", blob, flags=re.I):
        return False
    return not re.search(
        rf"\b(?:ask|tell|have|get|remind)\s+{escaped}\s+(?:to|that)\b",
        blob,
        flags=re.I,
    )


def _assignment_intent_member(blob, alias_index):
    """
    Resolve the expected doer when a roommate is named for a responsibility.

    Matches phrases like "Blake should…", "ask Sam to…", "remind Alex that…",
    or "Sam left wet laundry". Skips pure contact recipients ("text Alex").
    """
    text = blob or ""
    for alias, member in sorted(alias_index.items(), key=lambda item: -len(item[0])):
        escaped = re.escape(alias)
        if _is_recipient_only(text, alias):
            continue
        if re.search(
            rf"\b(?:ask|tell|have|get|remind)\s+{escaped}\s+(?:to|that|about)\b"
            rf"|\b{escaped}\s+(?:should|needs?\s+to|has\s+to|gotta|must|will|can)\b"
            rf"|\b{escaped}(?:'s|s)\s+turn\b"
            rf"|\b{escaped}\s+(?:left|forgot|owes|didn't|did\s+not)\b",
            text,
            flags=re.I,
        ):
            return member
    return None


def _best_clause_for_task(task, text):
    """Return the dump clause that overlaps this task, or None."""
    clauses = _concern_clauses(text)
    task_tokens = _content_tokens(
        f"{task.get('title', '')} {task.get('description', '')}"
    )
    best = None
    best_score = 0
    for clause in clauses:
        overlap = len(task_tokens & _content_tokens(clause))
        if overlap > best_score:
            best = clause
            best_score = overlap
    return best


def _assignee_from_mention(task, text, alias_index):
    """Assign only from this task's title or the dump clause it actually matches."""
    title = str(task.get("title") or "")
    clause = _best_clause_for_task(task, text)
    for blob in (title, clause or ""):
        named = _assignment_intent_member(blob, alias_index)
        if named is not None:
            return named
    for blob in (title, clause or ""):
        mentions = _members_mentioned(blob, alias_index)
        if len(mentions) != 1:
            continue
        only = mentions[0]
        aliases = _member_name_aliases(only)
        if any(_is_recipient_only(blob, alias) for alias in aliases):
            continue
        return only
    return None


def _attach_default_assignees(tasks, membership, text=""):
    """Prefer named roommates from the dump; otherwise round-robin suggestions."""
    if membership is None:
        return tasks
    members = list(workspace_assignees(membership.workspace))
    if not members:
        return tasks
    alias_index = _alias_index(members)
    rr_index = 0
    for task in tasks:
        named = _assignee_from_mention(task, text, alias_index)
        if named is not None:
            task["assignee"] = named.pk
            continue
        if task.get("assignee"):
            task["assignee"] = getattr(task["assignee"], "pk", task["assignee"])
            continue
        task["assignee"] = members[rr_index % len(members)].pk
        rr_index += 1
    return tasks


def _content_tokens(text):
    return {
        token
        for token in re.findall(r"[a-z0-9]{3,}", (text or "").lower())
        if token not in _STOP
    }


def _token_stems(tokens):
    stems = set()
    for token in tokens:
        stems.add(token)
        if token.endswith("s") and len(token) > 3:
            stems.add(token[:-1])
        else:
            stems.add(token + "s")
    return stems


def _task_grounded_in_input(task, text) -> bool:
    """Keep a draft when its title nouns match the dump; ignore invented descriptions."""
    text_lower = (text or "").lower()
    text_tokens = _token_stems(_content_tokens(text))
    title = str(task.get("title", ""))
    description = str(task.get("description", ""))
    title_tokens = _content_tokens(title)
    if not title_tokens:
        return False

    # "Buy kitchen" style nonsense when the dump is about cleaning, not shopping.
    if (
        task.get("task_type") == "SHOPPING" or title.lower().startswith("buy ")
    ) and not _BUY_SIGNAL.search(text or ""):
        if _ROOM_BUY.search(title) or _ROOM_BUY.search(description):
            return False

    distinctive = title_tokens - _ACTION
    needles = _token_stems(distinctive or title_tokens)
    return any(token in text_tokens or token in text_lower for token in needles)


def _filter_grounded_tasks(tasks, text):
    """Drop TinyLlama inventions; keep any drafts that stay faithful to the dump."""
    return [task for task in tasks or [] if _task_grounded_in_input(task, text)]


def _tasks_grounded_in_input(tasks, text) -> bool:
    """True when every remaining draft is grounded (compat helper for tests/callers)."""
    if not tasks:
        return False
    return len(_filter_grounded_tasks(tasks, text)) == len(tasks)


def _concern_clauses(text):
    """Rough split of a compound dump into separate spoken concerns."""
    chunks = re.split(
        r"[.!?;,]+|\balso\b|\bplus\b|"
        r"\s+\band\b(?=\s+(?:we|i|somebody|someone|can|the|my|our|"
        r"put|buy|take|clean|pay|clear|venmo|grab|get|plunge)\b)",
        text or "",
        flags=re.I,
    )
    return [chunk.strip() for chunk in chunks if len(_content_tokens(chunk)) >= 2]


def _input_coverage(tasks, text) -> float:
    needles = _content_tokens(text)
    if not needles:
        return 1.0
    blob = " ".join(
        f"{task.get('title', '')} {task.get('description', '')}".lower()
        for task in tasks or []
    )
    hits = sum(1 for token in needles if token in blob)
    return hits / len(needles)


def _looks_like_list_title(title):
    return bool(_LIST_TITLE.search(title or ""))


def _under_extracted(tasks, text) -> bool:
    """True when a multi-concern dump clearly collapsed into too few drafts."""
    units = concern_units(text)
    if len(units) >= 2 and len(tasks or []) < len(units):
        return True
    if any(_looks_like_list_title(task.get("title", "")) for task in tasks or []):
        return True
    if len(_content_tokens(text)) >= 8 and _input_coverage(tasks, text) < 0.55:
        return True
    return False


def _atomize_list_tasks(tasks, text):
    """Split merged shopping cards into one grounded task per item."""
    expanded = []
    for task in tasks or []:
        items = split_shopping_title(task.get("title", ""))
        if len(items) < 2:
            expanded.append(task)
            continue
        children = []
        for item in items:
            child = {
                **task,
                "title": item if item.lower().startswith("buy ") else f"Buy {item}",
                "task_type": "SHOPPING",
                "description": f"Purchase {item}.",
            }
            if _task_grounded_in_input(child, text):
                children.append(child)
        expanded.extend(children if len(children) >= 2 else [task])
    return expanded


def _drop_cancelled_tasks(tasks, text):
    """Drop drafts that only match a negated or already-done clause."""
    kept = []
    for task in tasks or []:
        clause = _best_clause_for_task(task, text)
        if clause and clause_is_cancelled(clause):
            continue
        kept.append(task)
    return kept


def _refine_drafts(tasks, text):
    return _drop_cancelled_tasks(_atomize_list_tasks(tasks, text), text)


def _merge_task_lists(*groups):
    """Prefer denser extractions while de-duplicating by title."""
    merged = []
    seen = set()
    for group in groups:
        for task in group or []:
            key = str(task.get("title", "")).casefold()
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(task)
            if len(merged) >= MAX_TASKS:
                return merged
    return merged


def _title_key_tokens(task):
    return _token_stems(_content_tokens(task.get("title", "")) - _ACTION)


def _similar_tasks(left, right):
    if _looks_like_list_title(left.get("title", "")) or _looks_like_list_title(
        right.get("title", "")
    ):
        return False
    left_keys = _title_key_tokens(left)
    right_keys = _title_key_tokens(right)
    if not left_keys or not right_keys:
        return False
    overlap = left_keys & right_keys
    if len(overlap) < 2:
        return False
    if left_keys <= right_keys or right_keys <= left_keys:
        return True
    return len(overlap) / len(left_keys | right_keys) >= 0.5


def _better_duplicate(left, right):
    left_rank = _TYPE_RANK.get(str(left.get("task_type", "")), 0)
    right_rank = _TYPE_RANK.get(str(right.get("task_type", "")), 0)
    if right_rank != left_rank:
        return right if right_rank > left_rank else left
    left_keys = _title_key_tokens(left)
    right_keys = _title_key_tokens(right)
    if len(right_keys) != len(left_keys):
        return right if len(right_keys) < len(left_keys) else left
    return left


def _drop_split_list_parents(tasks):
    """Drop a merged 'Buy X, Y, and Z' card once per-item shopping tasks exist."""
    rows = list(tasks or [])
    others = [task for task in rows if not _looks_like_list_title(task.get("title", ""))]
    kept = []
    for task in rows:
        title = task.get("title", "")
        if not _looks_like_list_title(title):
            kept.append(task)
            continue
        parent_tokens = _token_stems(
            _content_tokens(f"{title} {task.get('description', '')}")
        )
        children = 0
        for other in others:
            item_tokens = _title_key_tokens(other)
            if item_tokens and item_tokens <= parent_tokens:
                children += 1
        if children < 2:
            kept.append(task)
    return kept


def _dedupe_similar_tasks(tasks):
    """Collapse near-duplicate titles from overlapping extraction passes."""
    kept = []
    for task in tasks or []:
        match_index = next(
            (index for index, existing in enumerate(kept) if _similar_tasks(existing, task)),
            None,
        )
        if match_index is None:
            kept.append(task)
            continue
        kept[match_index] = _better_duplicate(kept[match_index], task)
        if len(kept) >= MAX_TASKS:
            break
    return kept[:MAX_TASKS]


def _consolidate_tasks(tasks):
    return _dedupe_similar_tasks(_drop_split_list_parents(tasks))


def _planner_fallback(text, membership):
    """Optional safety net only—never required for open natural language."""
    if membership is None or not has_planning_signals(text):
        return []
    planned = plan_from_brain_dump(text, membership=membership)
    if not planned:
        return []
    return _serialize_for_review(planned)


def _mock_suggestions(text, membership):
    # Deterministic demo path only. Prefer planner for clear shopping dumps.
    planned = _planner_fallback(text, membership)
    if planned:
        return _attach_default_assignees(planned, membership, text=text)
    return _attach_default_assignees(
        validate_suggestions({"tasks": [
            {"title": "Clean the kitchen", "task_type": "CHORE", "priority": "HIGH",
             "description": "Clean and organize the kitchen before guests arrive."},
            {"title": "Buy groceries", "task_type": "SHOPPING", "priority": "HIGH",
             "description": "Purchase groceries needed before the guests arrive."},
            {"title": "Repair bathroom tap", "task_type": "MAINTENANCE", "priority": "URGENT",
             "description": "Repair the leaking bathroom tap."},
        ], "error": None}),
        membership,
        text=text,
    )


def _extract_model_tasks(
    text, *, corrective=False, complete=False, already=None, members=None
):
    from .services.hf_local import extract_tasks

    result = extract_tasks(
        text,
        corrective=corrective,
        complete=complete,
        already=already,
        members=members,
    )
    if complete and not result.get("tasks"):
        return []
    return validate_suggestions(result)


def get_suggestions(text, membership=None):
    """
    Turn any natural-language household dump into reviewable task drafts.

    Local mode is LLM-only: extract, keep grounded titles, then ask the model
    again for anything still missing. No rule-based planner fills gaps.
    """
    mode = getattr(settings, "HESTIA_BRAIN_DUMP_BACKEND", "local")
    if mode == "mock":
        return _mock_suggestions(text, membership)
    if mode not in {"local", "groq"}:
        raise SuggestionsUnavailable()

    members = []
    if membership is not None:
        members = [
            (getattr(member, "display_name", "") or "").split()[0]
            for member in workspace_assignees(membership.workspace)
            if (getattr(member, "display_name", "") or "").strip()
        ]

    model_tasks = None
    try:
        model_tasks = _extract_model_tasks(
            text, corrective=False, members=members or None
        )
    except Exception:
        model_tasks = None

    grounded = _refine_drafts(
        _filter_grounded_tasks(model_tasks, text) if model_tasks else [],
        text,
    )
    if not grounded:
        try:
            model_tasks = _extract_model_tasks(
                text, corrective=True, members=members or None
            )
        except Exception:
            model_tasks = None
        grounded = _refine_drafts(
            _filter_grounded_tasks(model_tasks, text) if model_tasks else [],
            text,
        )

    if (not grounded) or _under_extracted(grounded, text):
        try:
            extra = _extract_model_tasks(
                text,
                complete=True,
                already=[task.get("title", "") for task in grounded],
                members=members or None,
            )
        except Exception:
            extra = []
        extra = _refine_drafts(_filter_grounded_tasks(extra, text), text)
        grounded = _merge_task_lists(grounded, extra)

    grounded = _consolidate_tasks(grounded)
    if grounded:
        return _attach_default_assignees(grounded, membership, text=text)
    raise SuggestionsUnavailable()


def validate_suggestions(result):
    if not isinstance(result, dict) or result.get("error") is not None:
        raise SuggestionsUnavailable()
    tasks = result.get("tasks")
    if not isinstance(tasks, list) or len(tasks) > MAX_TASKS:
        raise SuggestionsUnavailable()
    validated = []
    for task in tasks:
        keys = ("title", "task_type", "priority", "description")
        if not isinstance(task, dict) or any(not isinstance(task.get(key), str) for key in keys):
            raise SuggestionsUnavailable()
        # This form validates the actual model enums and title length, plus our
        # UI description cap. Unknown/protected keys are never passed through.
        form = ReviewTaskForm({key: task[key] for key in keys})
        if not form.is_valid():
            raise SuggestionsUnavailable()
        validated.append({key: form.cleaned_data[key] for key in keys})
    return validated
