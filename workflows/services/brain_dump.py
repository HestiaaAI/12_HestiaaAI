"""Shared Brain Dump contract (aligned with ai_prototype.ipynb on main)."""

from __future__ import annotations

import json
import re
from typing import Any

from workflows.models import Task

TASK_TYPES = {choice.value for choice in Task.TaskType}
PRIORITIES = {choice.value for choice in Task.Priority}
REQUIRED_FIELDS = {"title", "task_type", "priority", "description"}
TITLE_MAX = 200

_TOKEN = re.compile(r"[a-z0-9]{3,}")
_STOP = {
    "the", "and", "are", "our", "for", "with", "that", "this", "from", "have",
    "gotta", "need", "needs", "over", "coming", "tonight", "today", "we", "to",
    "get", "buy", "grab", "pick", "a", "an", "of", "out", "my", "your",
    "also", "then", "them", "they", "you", "can", "will", "would", "should",
}
_CANCELLED = re.compile(
    r"\balready\s+(?:took|did|done|paid|bought|cleaned|finished|emptied)\b"
    r"|\bdon'?t\b|\bdo\s+not\b|\bdoesn'?t\b|\bno\s+need\b|\bnever\s*mind\b"
    r"|\bnot\s+(?:going|gonna|needed)\b"
    r"|\bwe\s+(?:still\s+)?have\s+(?:enough|some)\b",
    re.I,
)
_NOISE = re.compile(
    r"^(?:ugh|anyway|ok|okay|so|oh)?\s*(?:brain\s*dump|before i forget)?[\s—–-]*$",
    re.I,
)
_SHOP_LEAD = re.compile(
    r"\b(?:out\s+of|ran\s+out\s+of|buy|grab|pick\s+up|gotta\s+get|need\s+to\s+get)\s+(.+)",
    re.I,
)
_NOT_SHOP_ITEM = re.compile(
    r"\b(?:is|are|was|were|due|should|needs?|has|have|clean|cleaned|messy)\b",
    re.I,
)
_ROOM = re.compile(
    r"\b(kitchen|bathroom|living\s+room|bedroom|laundry|garage|basement|hallway)\b",
    re.I,
)
_ACTION_START = (
    r"put|clear|buy|take|clean|pay|venmo|grab|get|plunge|set|wash|text|"
    r"call|fix|repair|empty|tidy"
)
_CLAUSE_SPLIT = re.compile(
    r"[.!?;]+|\balso\b|\bplus\b|\bbut\b|"
    rf"\s+and\s+(?=(?:then\s+)?(?:{_ACTION_START})\b)|"
    rf"\s+so\s+(?=(?:we\s+|i\s+|somebody\s+|someone\s+)?(?:should\s+|need\s+to\s+)?(?:{_ACTION_START})\b)|"
    r"\s+and\s+(?=we\b|i\b|somebody\b|someone\b|the\b|my\b|our\b|rent\b)|"
    r",\s*(?=we\b|i\b|somebody\b|someone\b|the\b|my\b|rent\b)",
    re.I,
)

# Shared instruction for open natural-language household dumps (any framing).
SYSTEM_INSTRUCTION = """You are Hestia's household task extraction assistant.
Read any natural-language household message—any wording, slang, or sentence shape—and extract every concrete responsibility.
Split compound requests. One task per responsibility. Never merge two items into one task.
A list of things people are out of or need to get is one SHOPPING task per item (oat milk, dish soap, and toilet paper → three Buy … tasks). Never put two products in one title.
A messy, dirty, or unusable room is its own CHORE named after that room (the kitchen is messy → Clean the kitchen).
If people are coming over or there is a party, include one prep CHORE that uses the user's word (party, guests, friends, or cousin).
Guest extras such as putting out towels or clearing a room are separate CHORE tasks.
Bills and rent are DEADLINE tasks, separate from Venmo or reimbursing a person (ERRAND).
Being home for a delivery or a timed window is APPOINTMENT, not CHORE.
Clogged drains, plungers, leaks, and repairs are MAINTENANCE.
Put nouns from the message into titles (Buy food if they said food; Clean the kitchen if the kitchen is messy).
Do not copy one person's name onto unrelated tasks. A name belongs only on the task that person was asked to do.
Each description covers only that one task — do not attach another deadline or item in the same description.
Skip anything already done, cancelled, or negated (don't buy milk / already took the trash out).
Return JSON only in this exact shape:
{"tasks":[{"title":"...","task_type":"CHORE|APPOINTMENT|DEADLINE|ERRAND|MAINTENANCE|SHOPPING|OTHER","priority":"LOW|MEDIUM|HIGH|URGENT","description":"..."}]}
Cover only what the message states or clearly implies. Never invent pets, yard work, shopping, repairs, or other topics the user did not mention.
Cleaning or tidying a room is CHORE, never SHOPPING. "Buy …" is only for things to purchase.
Do not add unrelated stock, shopping-list, or inventory items.
Use URGENT only for an immediate safety risk or a deadline within 24 hours. Keep titles and descriptions concise."""

EXAMPLES = [
    {
        "input": (
            "There's a party tonight and we're out of food, cups, and trash bags. "
            "The kitchen is messy too."
        ),
        "output": {"tasks": [
            {"title": "Prep for the party", "task_type": "CHORE", "priority": "HIGH", "description": "Get the home ready before the party tonight."},
            {"title": "Buy food", "task_type": "SHOPPING", "priority": "HIGH", "description": "Buy food for the party."},
            {"title": "Buy cups", "task_type": "SHOPPING", "priority": "HIGH", "description": "Buy cups for the party."},
            {"title": "Buy trash bags", "task_type": "SHOPPING", "priority": "HIGH", "description": "Buy trash bags for the party."},
            {"title": "Clean the kitchen", "task_type": "CHORE", "priority": "HIGH", "description": "Clean the messy kitchen."},
        ]},
    },
    {
        "input": (
            "blake should take the kitchen trash out tonight, the sink needs a plunger, "
            "somebody has to be home wednesday 1-3 for a sofa delivery, we're out of oat milk "
            "and dish soap, rent is due friday, I need to venmo alex, and put out towels for my cousin."
        ),
        "output": {"tasks": [
            {"title": "Take out the kitchen trash", "task_type": "CHORE", "priority": "HIGH", "description": "Empty the kitchen trash tonight."},
            {"title": "Plunge the sink", "task_type": "MAINTENANCE", "priority": "MEDIUM", "description": "Unclog the sink; a plunger is needed."},
            {"title": "Be home for sofa delivery", "task_type": "APPOINTMENT", "priority": "HIGH", "description": "Be home Wednesday 1-3 for the sofa delivery."},
            {"title": "Buy oat milk", "task_type": "SHOPPING", "priority": "HIGH", "description": "Purchase oat milk."},
            {"title": "Buy dish soap", "task_type": "SHOPPING", "priority": "HIGH", "description": "Purchase dish soap."},
            {"title": "Pay rent", "task_type": "DEADLINE", "priority": "HIGH", "description": "Rent is due Friday."},
            {"title": "Venmo Alex", "task_type": "ERRAND", "priority": "MEDIUM", "description": "Reimburse Alex."},
            {"title": "Put out towels", "task_type": "CHORE", "priority": "MEDIUM", "description": "Put out towels for the cousin."},
        ]},
    },
    {
        "input": "The trash is full and we are out of milk.",
        "output": {"tasks": [
            {"title": "Take out the trash", "task_type": "CHORE", "priority": "MEDIUM", "description": "Empty the full household trash bin."},
            {"title": "Buy milk", "task_type": "SHOPPING", "priority": "MEDIUM", "description": "Purchase milk for the household."},
        ]},
    },
    {
        "input": (
            "we're out of coffee filters and the dishwasher smells weird. "
            "also can someone pay the water bill before Friday"
        ),
        "output": {"tasks": [
            {"title": "Buy coffee filters", "task_type": "SHOPPING", "priority": "HIGH", "description": "Purchase coffee filters for the household."},
            {"title": "Check dishwasher smell", "task_type": "MAINTENANCE", "priority": "MEDIUM", "description": "Inspect and clean the dishwasher that smells weird."},
            {"title": "Pay the water bill", "task_type": "DEADLINE", "priority": "HIGH", "description": "Pay the water bill before Friday."},
        ]},
    },
    {
        "input": "friends are coming over and we gotta get board games, party cups and alcohol",
        "output": {"tasks": [
            {"title": "Prep for guests", "task_type": "CHORE", "priority": "HIGH", "description": "Get the home ready before friends arrive."},
            {"title": "Buy board games", "task_type": "SHOPPING", "priority": "HIGH", "description": "Pick up board games for the gathering."},
            {"title": "Buy party cups", "task_type": "SHOPPING", "priority": "HIGH", "description": "Pick up party cups for drinks."},
            {"title": "Buy alcohol", "task_type": "SHOPPING", "priority": "HIGH", "description": "Pick up alcohol for the gathering."},
        ]},
    },
    {
        "input": "hosting a board game night, help me prep for it",
        "output": {"tasks": [
            {"title": "Prep the space for game night", "task_type": "CHORE", "priority": "HIGH", "description": "Tidy the play area and set seating before people arrive."},
            {"title": "Set out board games", "task_type": "CHORE", "priority": "HIGH", "description": "Gather the board games and rules so guests can start playing."},
            {"title": "Plan post-party cleanup", "task_type": "CHORE", "priority": "MEDIUM", "description": "Empty trash and reset the room after guests leave."},
        ]},
    },
    {
        "input": "the house is messy and we gotta get the kitchen, bathroom, and living room cleaned. We also gotta take the trash out",
        "output": {"tasks": [
            {"title": "Clean the kitchen", "task_type": "CHORE", "priority": "HIGH", "description": "Clean and reset the kitchen."},
            {"title": "Clean the bathroom", "task_type": "CHORE", "priority": "HIGH", "description": "Clean and reset the bathroom."},
            {"title": "Clean the living room", "task_type": "CHORE", "priority": "HIGH", "description": "Tidy and clean the living room."},
            {"title": "Take out the trash", "task_type": "CHORE", "priority": "HIGH", "description": "Empty household trash and take the bags out."},
        ]},
    },
    {
        "input": "The gas stove smells like gas, and the hallway light bulb needs replacing.",
        "output": {"tasks": [
            {"title": "Check gas leak", "task_type": "MAINTENANCE", "priority": "URGENT", "description": "Stop using the stove and arrange an immediate gas safety inspection."},
            {"title": "Replace hallway light bulb", "task_type": "MAINTENANCE", "priority": "LOW", "description": "Replace the burned-out hallway light bulb."},
        ]},
    },
    {
        "input": "The dog needs a vet appointment and the living room needs vacuuming.",
        "output": {"tasks": [
            {"title": "Book vet appointment", "task_type": "APPOINTMENT", "priority": "MEDIUM", "description": "Schedule a veterinary appointment for the dog."},
            {"title": "Vacuum living room", "task_type": "CHORE", "priority": "LOW", "description": "Vacuum the living-room floor."},
        ]},
    },
]

# Back-compat aliases used by older helpers/tests.
INSTRUCTION = SYSTEM_INSTRUCTION
ONE_SHOT_EXAMPLES = ""  # built via shot_mode instead
FEW_SHOT_EXAMPLES = ""
MANY_SHOT_EXAMPLES = ""


def _tokens(text: str) -> list[str]:
    return [token for token in _TOKEN.findall((text or "").lower()) if token not in _STOP]


def clause_is_cancelled(clause: str) -> bool:
    """True when the clause is already done, negated, or explicitly skipped."""
    return bool(_CANCELLED.search(clause or ""))


def _shopping_items(clause: str) -> list[str]:
    """Split 'out of X, Y, and Z' into product names. Skip room-cleaning lists."""
    if re.search(r"\bclean", clause or "", re.I):
        return []
    match = _SHOP_LEAD.search(clause or "")
    if not match:
        return []
    rest = re.sub(
        r"\s+(?:are|is)\s+(?:missing|needed|gone)\s*\.?$",
        "",
        match.group(1),
        flags=re.I,
    )
    parts = [
        re.sub(r"^(?:the|some|more|a|an)\s+", "", piece.strip(), flags=re.I)
        for piece in re.split(r",|\band\b", rest)
    ]
    items = [
        piece for piece in parts
        if piece and len(_tokens(piece)) >= 1 and not _NOT_SHOP_ITEM.search(piece)
    ]
    return items if len(items) >= 2 else []


def _room_clean_units(clause: str) -> list[str]:
    if not re.search(r"\b(?:clean|cleaned|messy|tidy)\b", clause or "", re.I):
        return []
    rooms = [re.sub(r"\s+", " ", room.strip().lower()) for room in _ROOM.findall(clause or "")]
    rooms = list(dict.fromkeys(rooms))
    if len(rooms) < 2:
        return []
    return [f"Clean the {room}" for room in rooms]


def concern_units(text: str) -> list[str]:
    """
    Deterministic semantic decomposition for coverage and prompting.

    No extra model call. Drops cancelled/done clauses, splits shopping lists
    and multi-room cleaning, and keeps implied chores as the original clause.
    """
    chunks = [
        chunk.strip(" \t\n\r-—–,")
        for chunk in _CLAUSE_SPLIT.split(text or "")
    ]
    units: list[str] = []
    for chunk in chunks:
        if len(_TOKEN.findall(chunk.lower())) < 2 or _NOISE.match(chunk):
            continue
        if clause_is_cancelled(chunk):
            continue
        shop = _shopping_items(chunk)
        if shop:
            units.extend(f"Buy {item}" for item in shop)
            continue
        rooms = _room_clean_units(chunk)
        if rooms:
            units.extend(rooms)
            continue
        units.append(chunk)
    return units


def split_shopping_title(title: str) -> list[str]:
    """Turn a merged shopping title into product names (no model call)."""
    raw = (title or "").strip()
    if not raw:
        return []
    items = _shopping_items(raw)
    if len(items) >= 2:
        return items
    if not re.search(r",|\band\b", raw, re.I):
        return []
    return _shopping_items(f"buy {raw}")


class BrainDumpError(ValueError):
    """Raised when the model output cannot be turned into task drafts."""


def build_user_prompt(
    text: str,
    shot_mode: str = "few",
    *,
    members: list[str] | None = None,
) -> str:
    """Match Person 1 notebook prompt builder, plus decomposed concerns."""
    shot_counts = {"zero": 0, "one": 1, "few": 3, "many": 6}
    if shot_mode not in shot_counts:
        raise BrainDumpError(f"Unknown shot mode: {shot_mode}")
    cleaned = (text or "").strip()
    if not cleaned:
        raise BrainDumpError("Brain dump text is empty.")
    examples = EXAMPLES[: shot_counts[shot_mode]]
    example_text = "\n\n".join(
        f"Example input: {item['input']}\nExample output: {json.dumps(item['output'])}"
        for item in examples
    )
    prefix = f"{example_text}\n\n" if example_text else ""
    extra = ""
    names = [name.strip() for name in (members or []) if name and name.strip()]
    if names:
        extra += (
            f"\nHousehold members: {', '.join(names)}. "
            "Only put a name on the task that person was asked to do."
        )
    units = concern_units(cleaned)
    if units:
        extra += "\nCover each of these as its own task:\n" + "\n".join(
            f"- {unit}" for unit in units
        )
    return f"{prefix}Household message: {cleaned}{extra}\nJSON output:"


def build_prompt(brain_dump: str, *, examples: str = "", shot_mode: str = "few") -> str:
    """Build the user-side prompt. `examples` is ignored; use shot_mode."""
    del examples  # shared examples come from EXAMPLES + shot_mode
    return build_user_prompt(brain_dump, shot_mode=shot_mode)


def extract_json(text: str) -> Any:
    """Extract the first complete JSON object (Person 1 notebook logic)."""

    def reject_duplicate_keys(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"Duplicate JSON key: {key}")
            value[key] = item
        return value

    decoder = json.JSONDecoder(object_pairs_hook=reject_duplicate_keys)
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start() :])
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError("No valid JSON object found")


def validate_payload(payload: Any) -> list[str]:
    """Schema check matching the notebook (strict empty description)."""
    errors = []
    if not isinstance(payload, dict) or not isinstance(payload.get("tasks"), list):
        return ["Root must be an object containing a tasks list"]
    if not payload["tasks"]:
        errors.append("tasks must not be empty")
    for index, task in enumerate(payload["tasks"], start=1):
        if not isinstance(task, dict):
            errors.append(f"Task {index} is not an object")
            continue
        missing = REQUIRED_FIELDS - task.keys()
        if missing:
            errors.append(f"Task {index} missing: {sorted(missing)}")
        if task.get("task_type") not in TASK_TYPES:
            errors.append(f"Task {index} has invalid task_type")
        if task.get("priority") not in PRIORITIES:
            errors.append(f"Task {index} has invalid priority")
        if not str(task.get("title", "")).strip():
            errors.append(f"Task {index} has an empty title")
        if not str(task.get("description", "")).strip():
            errors.append(f"Task {index} has an empty description")
    return errors


def validate_task_draft(raw: Any) -> tuple[dict[str, str], list[str]]:
    """Normalize one task for Django drafts (coerce unknown enums)."""
    if not isinstance(raw, dict):
        raise BrainDumpError("Each task must be a JSON object.")
    title = str(raw.get("title") or "").strip()
    if not title:
        raise BrainDumpError("Task title is required.")
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX]
    description = str(raw.get("description") or "").strip()
    warnings: list[str] = []
    task_type = str(raw.get("task_type") or "").strip().upper().replace(" ", "_")
    if task_type not in TASK_TYPES:
        warnings.append(f"unknown task_type {raw.get('task_type')!r}; defaulted to OTHER")
        task_type = Task.TaskType.OTHER
    priority = str(raw.get("priority") or "").strip().upper().replace(" ", "_")
    if priority not in PRIORITIES:
        warnings.append(f"unknown priority {raw.get('priority')!r}; defaulted to MEDIUM")
        priority = Task.Priority.MEDIUM
    return {
        "title": title,
        "task_type": task_type,
        "priority": priority,
        "description": description,
    }, warnings


def parse_tasks_payload(raw_text: str) -> tuple[list[dict[str, str]], list[str]]:
    """Parse model text into validated task drafts plus warnings."""
    text = (raw_text or "").strip()
    if not text:
        raise BrainDumpError("Model returned empty output.")
    try:
        payload = extract_json(text)
    except ValueError as exc:
        raise BrainDumpError(f"Model output is not valid JSON: {exc}") from exc

    schema_errors = validate_payload(payload)
    warnings = list(schema_errors)

    items = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise BrainDumpError('JSON must be {"tasks": [...]}')

    drafts: list[dict[str, str]] = []
    for index, item in enumerate(items):
        try:
            draft, item_warnings = validate_task_draft(item)
        except BrainDumpError as exc:
            warnings.append(f"skipped task[{index}]: {exc}")
            continue
        # Notebook rejects empty description; for Django drafts allow blank after warn.
        if not draft["description"]:
            warnings.append(f"task[{index}]: empty description")
        drafts.append(draft)
        warnings.extend(f"task[{index}]: {w}" for w in item_warnings)

    if not drafts:
        raise BrainDumpError(
            "No valid tasks could be parsed from model output."
            + ((" " + " | ".join(schema_errors)) if schema_errors else "")
        )
    return drafts, warnings
