"""Read-only household facts for Ask Hestia (authorize → filter → answer)."""

from __future__ import annotations

from datetime import timedelta
from time import perf_counter

from django.db.models import Prefetch, Q
from django.urls import reverse
from django.utils import timezone

from expenses.models import PurchaseItem, RecurringBill, Settlement
from expenses.services import payment_plan
from households.models import Membership
from inventory.expiry import SOON_DAYS, expiring_batches, household_today
from inventory.models import GroceryBatch
from workflows.models import Assignment, TaskOccurrence
from workflows.services.ask_hestia_intent import (
    INTENT_AMBIGUOUS,
    INTENT_BALANCES,
    INTENT_CHORES,
    INTENT_EVENTS,
    INTENT_GROCERIES,
    INTENT_HANDBOOK,
    INTENT_PLAN,
    INTENT_RULES,
    INTENT_SHOPPING,
    INTENT_STOCK,
    LIVE_INTENTS,
    classify_intent,
    intents_to_answer,
    stock_item_name,
    stock_storage,
)
from workflows.task_workflow import open_occurrence_filter

STATUS_OK = "ok"
STATUS_NO_HOUSEHOLD = "no_household"
STATUS_EMPTY_DATA = "empty_data"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_ACCESS_DENIED = "access_denied"
STATUS_MODEL_UNAVAILABLE = "model_unavailable"
STATUS_NO_CONTEXT = "no_context"


def _usd(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def authorize_membership(membership):
    """
    Re-check that the caller still has an active membership in the selected household.

    Returns a fresh Membership or None when access was revoked / deactivated.
    """
    if membership is None:
        return None
    try:
        return Membership.objects.select_related("workspace", "user").get(
            pk=membership.pk,
            user_id=membership.user_id,
            workspace_id=membership.workspace_id,
            is_active=True,
            user__is_active=True,
        )
    except Membership.DoesNotExist:
        return None


def _accepted_assignments():
    return Prefetch(
        "assignments",
        queryset=Assignment.objects.filter(
            state=Assignment.AssignmentState.ACCEPTED
        ).select_related("offered_to_membership"),
        to_attr="accepted_assignments",
    )


def chores_due_today(membership, today=None):
    """
    Open occurrences due today that the viewer may see:
    - assigned to the viewer, or
    - unassigned (shared household work).
    Assignments to other members stay private to Ask Hestia.
    """
    workspace = membership.workspace
    day = today or household_today(workspace)
    rows = list(
        TaskOccurrence.objects.filter(
            open_occurrence_filter(),
            task__workspace=workspace,
            due_at__date=day,
        )
        .select_related("task")
        .prefetch_related(_accepted_assignments())
        .order_by("due_at", "task__title", "pk")[:40]
    )
    visible = []
    for occurrence in rows:
        accepted = getattr(occurrence, "accepted_assignments", None) or []
        if not accepted:
            visible.append(occurrence)
            continue
        if any(row.offered_to_membership_id == membership.pk for row in accepted):
            visible.append(occurrence)
    return visible[:12]


def groceries_use_soon(membership, today=None):
    workspace = membership.workspace
    day = today or household_today(workspace)
    return list(expiring_batches(workspace, day).filter(expires_on__gte=day)[:12])


def groceries_in_stock(membership, item_name=None, storage=None):
    """Active grocery batches the viewer may see (household-scoped inventory)."""
    rows = GroceryBatch.objects.filter(
        workspace=membership.workspace,
        state=GroceryBatch.State.ACTIVE,
    )
    if item_name:
        rows = rows.filter(name__icontains=item_name)
    if storage:
        rows = rows.filter(storage=storage)
    return list(rows.order_by("name", "expires_on", "pk")[:12])


def events_this_week(membership, today=None):
    """Active recurring bills the viewer participates in, due within the next 7 days."""
    workspace = membership.workspace
    day = today or household_today(workspace)
    end = day + timedelta(days=7)
    return list(
        RecurringBill.objects.filter(
            workspace=workspace,
            active=True,
            next_due__gte=day,
            next_due__lte=end,
            participants=membership,
        )
        .distinct()
        .order_by("next_due", "pk")[:12]
    )


def shopping_visible_to(membership):
    """
    Open purchase-list rows the viewer is allowed to see.

    Household-scoped items are shared. Personal / opt-in items stay with the
    requester and anyone who already claimed them (birthday-list style privacy).
    """
    workspace = membership.workspace
    claimed = PurchaseItem.objects.filter(
        workspace=workspace,
        state="open",
        claims__member=membership,
    )
    mine_or_shared = PurchaseItem.objects.filter(
        workspace=workspace,
        state="open",
    ).filter(Q(scope="household") | Q(requested_by=membership))
    return list(
        (mine_or_shared | claimed)
        .distinct()
        .select_related("requested_by")
        .order_by("-created_at", "pk")[:12]
    )


def viewer_balance_facts(membership):
    workspace = membership.workspace
    people = {
        member.pk: member
        for member in Membership.objects.filter(workspace=workspace).select_related("user")
    }
    owed_by_me = []
    owed_to_me = []
    for row in payment_plan(workspace):
        amount = int(row["amount_cents"])
        if amount <= 0:
            continue
        sender = people.get(row["sender_id"])
        receiver = people.get(row["receiver_id"])
        if sender is None or receiver is None:
            continue
        if row["sender_id"] == membership.pk:
            owed_by_me.append({"other": receiver.display_name, "amount_cents": amount})
        elif row["receiver_id"] == membership.pk:
            owed_to_me.append({"other": sender.display_name, "amount_cents": amount})

    pending = list(
        Settlement.objects.filter(
            workspace=workspace,
            status=Settlement.Status.PENDING,
        )
        .filter(Q(sender_id=membership.pk) | Q(receiver_id=membership.pk))
        .select_related("sender", "receiver")
        .order_by("created_at", "pk")[:12]
    )
    return {
        "owed_by_me": owed_by_me,
        "owed_to_me": owed_to_me,
        "pending": pending,
    }


def _assignee_label(occurrence):
    accepted = getattr(occurrence, "accepted_assignments", None) or []
    if not accepted:
        return "unassigned"
    member = accepted[0].offered_to_membership
    return member.display_name if member else "unassigned"


def _result(status, intent, answer, links, started, **extra):
    payload = {
        "status": status,
        "intent": intent,
        "answer": answer,
        "sources": [],
        "links": links,
        "model_id": "household-facts",
        "embedding_model_id": None,
        "latency_seconds": round(perf_counter() - started, 3),
    }
    payload.update(extra)
    return payload


def _format_chores(occurrences, today, board_url):
    links = [{"label": "Open tasks due today", "url": board_url}]
    if not occurrences:
        return STATUS_EMPTY_DATA, f"Nothing assigned to you is due today ({today.isoformat()}).", links
    lines = []
    for occurrence in occurrences:
        title = occurrence.task.title
        when = timezone.localtime(occurrence.due_at).strftime("%H:%M") if occurrence.due_at else "all day"
        lines.append(f"- {title} ({when}, {_assignee_label(occurrence)})")
    return STATUS_OK, f"Due today ({today.isoformat()}) for you:\n" + "\n".join(lines), links


def _format_groceries(batches, today, groceries_url):
    links = [{"label": "Open groceries", "url": groceries_url}]
    if not batches:
        return STATUS_EMPTY_DATA, f"No groceries are set to expire within {SOON_DAYS} days.", links
    lines = []
    for batch in batches:
        qty = f"{batch.quantity.normalize()} {batch.unit}".strip()
        lines.append(
            f"- {batch.name} ({qty}, {batch.get_storage_display()}, expires {batch.expires_on.isoformat()})"
        )
    return (
        STATUS_OK,
        f"Use soon (by {today.isoformat()} + {SOON_DAYS} days):\n" + "\n".join(lines),
        links,
    )


def _format_stock(batches, item_name, groceries_url):
    links = [{"label": "Open groceries", "url": groceries_url}]
    if item_name and not batches:
        return (
            STATUS_EMPTY_DATA,
            f'No stock matching "{item_name}" is in this household.',
            links,
        )
    if not batches:
        return STATUS_EMPTY_DATA, "Nothing is currently marked in stock.", links
    lines = []
    for batch in batches:
        qty = f"{batch.quantity.normalize()} {batch.unit}".strip()
        expiry = f", expires {batch.expires_on.isoformat()}" if batch.expires_on else ""
        lines.append(f"- {batch.name} ({qty}, {batch.get_storage_display()}{expiry})")
    heading = f"Yes — {item_name} in stock:" if item_name else "Currently in stock:"
    return STATUS_OK, heading + "\n" + "\n".join(lines), links


def _format_balances(facts, settle_url):
    links = [{"label": "Open settle-up", "url": settle_url}]
    lines = []
    for row in facts["owed_by_me"]:
        lines.append(f"- You owe {row['other']} {_usd(row['amount_cents'])}")
    for row in facts["owed_to_me"]:
        lines.append(f"- {row['other']} owes you {_usd(row['amount_cents'])}")
    for payment in facts["pending"]:
        lines.append(
            f"- Pending: {payment.sender.display_name} → {payment.receiver.display_name} "
            f"{_usd(payment.amount_cents)} (waiting for confirmation)"
        )
    if not lines:
        return (
            STATUS_EMPTY_DATA,
            "You are settled up with your roommates. No open debts or pending payments involve you.",
            links,
        )
    return STATUS_OK, "Your balances in this household:\n" + "\n".join(lines), links


def _format_events(bills, today, calendar_url):
    links = [{"label": "Open bill calendar", "url": calendar_url}]
    if not bills:
        return (
            STATUS_EMPTY_DATA,
            f"No bills on your calendar from {today.isoformat()} through the next 7 days.",
            links,
        )
    lines = [
        f"- {bill.title} ({_usd(bill.amount_cents)}, due {bill.next_due.isoformat()})"
        for bill in bills
    ]
    return STATUS_OK, "Coming up on your bill calendar this week:\n" + "\n".join(lines), links


def _format_shopping(items, shopping_url):
    links = [{"label": "Open shopping list", "url": shopping_url}]
    if not items:
        return STATUS_EMPTY_DATA, "No open shopping-list items are visible to you.", links
    lines = []
    for item in items:
        owner = item.requested_by.display_name if item.requested_by_id else "household"
        scope = "shared" if item.scope == "household" else f"for {owner}"
        lines.append(f"- {item.name} (×{item.total_units}, {scope})")
    return STATUS_OK, "Shopping list items you can see:\n" + "\n".join(lines), links


def _plan_answer(question: str):
    from urllib.parse import quote

    dump_url = reverse("ai_tasks:brain-dump")
    if question.strip():
        dump_url = f"{dump_url}?text={quote(question.strip()[:4000])}"
    return (
        STATUS_OK,
        "I can turn that free-form note into separate household tasks with the local organizer. "
        "You'll review, edit, and assign everything before anything is saved.",
        [{"label": "Extract tasks in Organize with AI", "url": dump_url}],
    )


def _facts_for_intent(membership, clause, intent, today, urls):
    if intent == INTENT_PLAN:
        return _plan_answer(clause)
    if intent == INTENT_CHORES:
        return _format_chores(chores_due_today(membership, today), today, urls["board"])
    if intent == INTENT_GROCERIES:
        return _format_groceries(
            groceries_use_soon(membership, today), today, urls["groceries"]
        )
    if intent == INTENT_STOCK:
        known_names = GroceryBatch.objects.filter(
            workspace=membership.workspace,
            state=GroceryBatch.State.ACTIVE,
        ).values_list("name", flat=True)[:40]
        item_name = stock_item_name(clause, known_names=known_names)
        return _format_stock(
            groceries_in_stock(
                membership,
                item_name or None,
                storage=None if item_name else stock_storage(clause),
            ),
            item_name,
            urls["groceries"],
        )
    if intent == INTENT_BALANCES:
        return _format_balances(viewer_balance_facts(membership), urls["settle"])
    if intent == INTENT_EVENTS:
        return _format_events(
            events_this_week(membership, today), today, urls["calendar"]
        )
    if intent == INTENT_SHOPPING:
        return _format_shopping(shopping_visible_to(membership), urls["shopping"])
    return None


def answer_from_household(membership, question: str):
    """
    Return a household fact answer for live intents, or None to fall back to handbook.

    Never mutates data, invents money amounts, or returns another member's private rows.
    Compound questions can return up to two household topics without an extra model call.
    """
    started = perf_counter()
    topics = intents_to_answer(question)
    live_topics = [(clause, intent) for clause, intent in topics if intent in LIVE_INTENTS]

    if not live_topics:
        intent = topics[0][1] if topics else INTENT_HANDBOOK
        if intent == INTENT_AMBIGUOUS:
            return _result(
                STATUS_AMBIGUOUS,
                INTENT_AMBIGUOUS,
                "That question matches more than one household topic. Ask about chores, "
                "groceries, bills, shopping, or balances separately.",
                [],
                started,
            )
        return None

    intent = live_topics[0][1] if len(live_topics) == 1 else "+".join(
        part[1] for part in live_topics
    )

    if membership is None:
        return _result(
            STATUS_NO_HOUSEHOLD,
            intent,
            "Select a household to answer questions about your chores, groceries, bills, balances, or plans.",
            [{"label": "Choose a household", "url": reverse("households:list")}],
            started,
        )

    membership = authorize_membership(membership)
    if membership is None:
        return _result(
            STATUS_ACCESS_DENIED,
            intent,
            "You no longer have access to this household. Switch households or ask an owner for a new invite.",
            [{"label": "Choose a household", "url": reverse("households:list")}],
            started,
        )

    workspace = membership.workspace
    today = household_today(workspace)
    urls = {
        "board": f"{reverse('task_forms:board')}?day={today.isoformat()}",
        "groceries": reverse("groceries:workspace", kwargs={"workspace_id": workspace.pk}),
        "settle": reverse("expenses:settle", kwargs={"workspace_id": workspace.pk}),
        "calendar": reverse("expenses:recurring", kwargs={"workspace_id": workspace.pk}),
        "shopping": reverse("groceries:shopping", kwargs={"workspace_id": workspace.pk}),
    }

    answers = []
    links = []
    seen_urls = set()
    statuses = []
    for clause, topic in live_topics:
        formatted = _facts_for_intent(membership, clause, topic, today, urls)
        if formatted is None:
            continue
        status, answer, part_links = formatted
        statuses.append(status)
        answers.append(answer)
        for link in part_links:
            if link["url"] in seen_urls:
                continue
            seen_urls.add(link["url"])
            links.append(link)

    if not answers:
        return None
    overall = STATUS_OK if STATUS_OK in statuses else statuses[0]
    return _result(overall, intent, "\n\n".join(answers), links, started)
