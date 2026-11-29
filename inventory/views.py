import logging
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_http_methods, require_POST

from households.models import Membership, Workspace
from households.context import require_household, HouseholdRequired, fresh_household
from households.energy import WeatherUnavailable, find_location, outdoor_temperatures, recommend_temperature
from households.energy_forms import ThermostatPreferenceForm, WeatherLocationForm
from households.models import ThermostatPreference
from inventory import grocery_ai
from inventory.expiry import (
    SOON_DAYS, batch_snapshot, expiring_batches, household_today, suggestion_inputs,
)
from inventory.forms import ConsumeStockForm, GroceryBatchForm, ReceiptBatchFormSet
from inventory.models import GroceryBatch, StockReceiptConfirmation
from inventory.receipt import MAX_RECEIPT_TEXT, MAX_RECEIPT_ROWS, receipt_drafts, receipt_purchase_date
from inventory.stock import consume_stock, group_stock, save_reviewed_stock
from workflows.models import Task, TaskOccurrence


logger = logging.getLogger(__name__)
SUGGESTION_SALT = "inventory.grocery-suggestion"
SUGGESTION_AGE = 30 * 60
STOCK_REVIEW_SALT = "inventory.stock-review"
STOCK_REVIEW_AGE = 24 * 60 * 60


def memberships(request):
    return Membership.objects.filter(user=request.user, is_active=True).select_related("workspace")


def membership_for(request, workspace_id):
    member = require_household(request)
    if member.workspace_id != workspace_id:
        raise Http404
    return member


def fresh_member(request, workspace_id):
    try:
        return Membership.objects.select_for_update(of=('self',)).get(user=request.user, user__is_active=True, workspace_id=workspace_id, is_active=True)
    except Membership.DoesNotExist:
        raise HouseholdRequired()


def grocery_page(request, member, **extra):
    workspace = member.workspace
    today = household_today(workspace)
    batches = GroceryBatch.objects.filter(workspace=workspace)
    storage = request.GET.get("storage", "")
    active = batches.filter(state=GroceryBatch.State.ACTIVE)
    if storage in GroceryBatch.Storage.values:
        active = active.filter(storage=storage)
    alerts = expiring_batches(workspace, today)
    return render(request, "inventory/groceries.html", {
        "workspace": workspace,
        "memberships": memberships(request),
        "stock_groups": group_stock(active),
        "history": batches.exclude(state=GroceryBatch.State.ACTIVE).order_by("-closed_at")[:12],
        "today": today,
        "overdue": alerts.filter(expires_on__lt=today),
        "soon": alerts.filter(expires_on__gte=today),
        "soon_days": SOON_DAYS,
        "storage": storage,
        "storage_choices": GroceryBatch.Storage.choices,
        **extra,
    })


@login_required
def groceries(request, workspace_id=None):
    if workspace_id is None:
        member = require_household(request)
        if member is None:
            return render(request, "inventory/no_household.html")
        return redirect("groceries:workspace", workspace_id=member.workspace_id)
    return grocery_page(request, membership_for(request, workspace_id))


@login_required
def household(request):
    return redirect('households:detail')


@login_required
@require_http_methods(["GET", "POST"])
def edit_batch(request, workspace_id, batch_id=None):
    workspace = membership_for(request, workspace_id).workspace
    batches = GroceryBatch.objects.filter(workspace=workspace, state=GroceryBatch.State.ACTIVE)
    with transaction.atomic():
        if request.method == "POST":
            Workspace.objects.select_for_update().get(pk=workspace_id)
            fresh_member(request, workspace_id)
            batches = batches.select_for_update()
        batch = get_object_or_404(batches, pk=batch_id) if batch_id else None
        form = GroceryBatchForm(request.POST if request.method == "POST" else None, instance=batch)
        if request.method == "POST" and form.is_valid():
            fresh_member(request, workspace_id)
            saved = form.save(commit=False)
            saved.workspace = workspace
            saved.save()
            messages.success(request, "Grocery batch updated." if batch_id else "Grocery batch added.")
            return redirect("groceries:workspace", workspace_id=workspace_id)
    return render(request, "inventory/batch_form.html", {
        "workspace": workspace, "batch": batch, "form": form,
    })


@login_required
@require_POST
def close_batch(request, workspace_id, batch_id):
    membership_for(request, workspace_id)
    state = request.POST.get("state")
    if state not in (GroceryBatch.State.CONSUMED, GroceryBatch.State.DISCARDED):
        raise Http404
    batch = get_object_or_404(GroceryBatch, workspace_id=workspace_id, pk=batch_id)
    with transaction.atomic():
        Workspace.objects.select_for_update().get(pk=workspace_id)
        fresh_member(request, workspace_id)
        changed = GroceryBatch.objects.filter(pk=batch.pk, state=GroceryBatch.State.ACTIVE).update(
            state=state, closed_at=timezone.now(),
        )
    if changed:
        messages.success(request, f"Marked {batch.name} as {state}.")
    return redirect("groceries:workspace", workspace_id=workspace_id)


@login_required
@require_POST
def consume_group(request, workspace_id, batch_id):
    membership_for(request, workspace_id)
    form = ConsumeStockForm(request.POST)
    if form.is_valid():
        with transaction.atomic():
            Workspace.objects.select_for_update().get(pk=workspace_id)
            fresh_member(request, workspace_id)
            active = GroceryBatch.objects.select_for_update().filter(
                workspace_id=workspace_id, state=GroceryBatch.State.ACTIVE,
            )
            groups = group_stock(active)
            group = next((g for g in groups if g.first.pk == batch_id), None)
            quantity = form.cleaned_data["quantity"]
            if group is None or group.revision != form.cleaned_data["revision"]:
                messages.error(request, "Stock changed. Review the updated batches before trying again.")
            elif form.cleaned_data['batch'] and not any(b.pk == form.cleaned_data['batch'] for b in group.batches):
                messages.error(request, "Choose a batch from this product’s current stock.")
            elif quantity > (next(b.quantity for b in group.batches if b.pk == form.cleaned_data['batch']) if form.cleaned_data['batch'] else group.quantity):
                messages.error(request, "Enter a quantity no greater than what is in stock.")
            else:
                if form.cleaned_data["batch"]:
                    group.batches = [b for b in group.batches if b.pk == form.cleaned_data["batch"]]
                consume_stock(group, quantity)
                messages.success(request, f"Recorded consumption for {group.first.name}.")
    else:
        messages.error(request, "Enter a positive quantity with up to three decimal places.")
    return redirect("groceries:workspace", workspace_id=workspace_id)


@login_required
@require_POST
def suggest(request, workspace_id):
    member = membership_for(request, workspace_id)
    member = fresh_household(request)
    batches = suggestion_inputs(member.workspace, household_today(member.workspace))
    if not batches:
        messages.info(request, "Add a grocery batch expiring soon to get a meal idea.")
        return redirect("groceries:workspace", workspace_id=workspace_id)
    try:
        idea = grocery_ai.meal_idea(batches)
    except Exception:
        logger.exception("Grocery suggestion failed")
        return grocery_page(request, member, suggestion_error="Meal ideas are unavailable right now. Try again shortly.")
    token = signing.dumps({
        "member": member.pk, "workspace": workspace_id, "idea": idea, "batches": batch_snapshot(batches),
    }, salt=SUGGESTION_SALT)
    return grocery_page(request, member, idea=idea, suggestion_token=token)


@login_required
@require_POST
def approve(request, workspace_id):
    member = membership_for(request, workspace_id)
    try:
        draft = signing.loads(request.POST.get("suggestion", ""), salt=SUGGESTION_SALT,
                              max_age=SUGGESTION_AGE)
        if draft["member"] != member.pk or draft["workspace"] != workspace_id:
            raise signing.BadSignature
    except signing.BadSignature:
        messages.error(request, "This suggestion has expired or is invalid. Generate another meal idea.")
        return redirect("groceries:workspace", workspace_id=workspace_id)

    with transaction.atomic():
        workspace = Workspace.objects.select_for_update().get(pk=workspace_id)
        member = fresh_member(request, workspace_id)
        today = household_today(workspace)
        batches = suggestion_inputs(workspace, today)
        if draft["batches"] != batch_snapshot(batches):
            messages.info(request, "Your groceries have changed. Generate a new idea using the current batches.")
            return redirect("groceries:workspace", workspace_id=workspace_id)
        names = ", ".join(dict.fromkeys(batch.name for batch in batches))
        title = f"Use up {names[:145]} ({today:%Y-%m-%d}) · groceries"
        task, created = Task.objects.get_or_create(
            workspace=workspace, title=title,
            defaults={
                "description": draft["idea"], "created_by_membership": member,
                "task_type": Task.TaskType.CHORE,
            },
        )
        if created:
            TaskOccurrence.objects.create(task=task)
    messages.success(request, "Added the meal idea to Tasks." if created else "This grocery task is already on the board.")
    return redirect(task)



@login_required
@require_http_methods(["GET", "POST"])
def scan_receipt(request, workspace_id):
    actor = membership_for(request, workspace_id)
    workspace = actor.workspace
    review = None
    review_token = ""
    receipt_error = ""
    if request.method == "POST":
        if request.POST.get("action") == "review":
            receipts = request.POST.getlist("receipt_text")
            if len(receipts) > 5:
                receipt_error = "Use at most five receipts at once."
            elif any(len(text) > MAX_RECEIPT_TEXT for text in receipts):
                receipt_error = "The receipt text is too long. Use a shorter receipt or add batches manually."
            else:
                fresh_household(request)
                today = household_today(workspace)
                rows = [
                    row for text in receipts
                    for row in receipt_drafts(text, receipt_purchase_date(text, fallback=today))
                ]
                if len(rows) > MAX_RECEIPT_ROWS:
                    receipt_error = "Use at most 40 grocery items at once. Scan fewer receipts."
                elif rows:
                    review = ReceiptBatchFormSet(initial=rows)
                    review_token = signing.dumps({
                        "actor": actor.pk,
                        "workspace": workspace_id,
                        "nonce": str(uuid4()),
                        "dates": [row["expires_on"].isoformat() if row["expires_on"] else None for row in rows],
                    }, salt=STOCK_REVIEW_SALT)
                else:
                    receipt_error = "No grocery rows found. Try a clearer photo or add batches manually."
        elif request.POST.get("action") == "save":
            review_token = request.POST.get("review_token", "")
            try:
                draft = signing.loads(review_token, salt=STOCK_REVIEW_SALT, max_age=STOCK_REVIEW_AGE)
                if draft["actor"] != actor.pk or draft["workspace"] != workspace_id:
                    raise signing.BadSignature
            except signing.BadSignature:
                draft = None
                receipt_error = "This stock review is invalid or expired. Scan the receipt again."
            if draft:
                initial = [{"expires_on": parse_date(value) if value else None} for value in draft["dates"]]
                review = ReceiptBatchFormSet(request.POST, initial=initial)
            if review is not None and review.is_valid():
                if review.total_form_count() != len(initial) or review.initial_form_count() != len(initial):
                    return HttpResponseBadRequest("The receipt row count changed. Scan the receipt again.")
                with transaction.atomic():
                    Workspace.objects.select_for_update().get(pk=workspace_id)
                    fresh_member(request, workspace_id)
                    _, created = StockReceiptConfirmation.objects.get_or_create(
                        pk=draft["nonce"], workspace=workspace,
                    )
                    if created:
                        save_reviewed_stock(workspace, review.forms)
                messages.success(request, "Reviewed groceries added to your household.")
                return redirect("groceries:workspace", workspace_id=workspace_id)
        else:
            raise Http404
    return render(request, "inventory/scan_receipt.html", {
        "workspace": workspace, "review": review, "receipt_error": receipt_error,
        "review_token": review_token,
    })



@login_required
@require_http_methods(["GET", "POST"])
def household_energy(request, workspace_id):
    member = membership_for(request, workspace_id)
    workspace = member.workspace
    can_set_location = member.role == Membership.MemberRole.OWNER
    roommates = workspace.memberships.filter(is_active=True, user__isnull=False)
    preference = ThermostatPreference.objects.filter(membership=member).first()
    preferences_form = ThermostatPreferenceForm(instance=preference)
    location_form = WeatherLocationForm(initial={"location": workspace.weather_location})
    period = request.GET.get("period")
    if period not in ("day", "night"):
        period = None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "preferences":
            preferences_form = ThermostatPreferenceForm(request.POST, instance=preference)
            if preferences_form.is_valid():
                from expenses.services import lock_household
                with transaction.atomic():
                    member = lock_household(member)
                    workspace = member.workspace
                    ThermostatPreference.objects.update_or_create(
                        membership=member, defaults=preferences_form.cleaned_data,
                    )
                messages.success(request, "Your comfort ranges are saved.")
                return redirect("groceries:energy", workspace_id=workspace_id)
        elif action == "location" and can_set_location:
            location_form = WeatherLocationForm(request.POST)
            if location_form.is_valid():
                query = location_form.cleaned_data["location"]
                try:
                    current = fresh_household(request)
                    if current.role != Membership.MemberRole.OWNER:
                        from django.core.exceptions import PermissionDenied
                        raise PermissionDenied
                    location = find_location(query)
                except WeatherUnavailable as exc:
                    location_form.add_error("location", str(exc))
                else:
                    from expenses.services import lock_household
                    from django.core.exceptions import PermissionDenied
                    with transaction.atomic():
                        member = lock_household(member)
                        workspace = member.workspace
                        if member.role != Membership.MemberRole.OWNER:
                            raise PermissionDenied
                        workspace.weather_location = query
                        workspace.save(update_fields=["weather_location", "updated_at"])
                    messages.success(request, f"Weather location set to {location['label']}.")
                    return redirect("groceries:energy", workspace_id=workspace_id)
        else:
            raise Http404

    preferences = list(ThermostatPreference.objects.filter(membership__in=roommates)
                       .select_related("membership").order_by("membership__display_name", "pk"))
    recommendation = None
    weather_error = ""
    if period and preferences and workspace.weather_location:
        ranges = [(getattr(item, f"{period}_min"), getattr(item, f"{period}_max"))
                  for item in preferences]
        try:
            fresh_household(request)
            location = find_location(workspace.weather_location)
            temperatures = outdoor_temperatures(location, period)
        except WeatherUnavailable as exc:
            weather_error = str(exc)
        else:
            setpoint = recommend_temperature(ranges, temperatures)
            recommendation = {
                "setpoint": setpoint,
                "location": location["label"],
                "outdoor_low": min(temperatures),
                "outdoor_high": max(temperatures),
                "outside_ranges": [
                    {"name": item.membership.display_name, "low": low, "high": high}
                    for item, (low, high) in zip(preferences, ranges)
                    if not low <= setpoint <= high
                ],
            }
    return render(request, "inventory/energy.html", {
        "workspace": workspace, "can_set_location": can_set_location,
        "preferences_form": preferences_form, "location_form": location_form,
        "responses": len(preferences), "roommate_count": roommates.count(), "period": period,
        "recommendation": recommendation, "weather_error": weather_error,
    })
