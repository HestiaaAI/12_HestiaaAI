"""Generate, review, and explicitly confirm tasks without automatic writes."""
import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from households.models import Membership, Workspace
from households.context import require_household, fresh_household
from .ai_adapter import get_suggestions
from .ai_breakdown import suggest_steps
from .ai_forms import BrainDumpForm, ConfirmationForm, TaskReviewFormSet
from .task_workflow import create_task_with_schedule

SALT = "workflows.brain-dump-review"
DRAFT_KEY = "brain_dump_draft"


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def brain_dump(request):
    selected = require_household(request)
    initial = {}
    prefill = (request.GET.get("text") or request.GET.get("q") or "").strip()
    if prefill and request.method == "GET":
        initial["text"] = prefill[:4000]
    context = {
        "input_form": BrainDumpForm(
            user=request.user, membership=selected, initial=initial or None
        ),
        "breakdown_available": bool(getattr(settings, "HESTIA_TASK_BREAKDOWN_CALLABLE", "")),
        "mock_mode": getattr(settings, "HESTIA_BRAIN_DUMP_BACKEND", "local") == "mock",
    }
    if request.method == "POST":
        action = request.POST.get("action")
        if "breakdown_index" in request.POST:
            action = "breakdown"
        if action == "generate":
            form = BrainDumpForm(request.POST, user=request.user, membership=selected)
            context["input_form"] = form
            if form.is_valid():
                fresh = fresh_household(request)
                try:
                    tasks = get_suggestions(form.cleaned_data["text"], membership=fresh)
                except Exception:
                    # Never expose provider exceptions, credentials, or raw output.
                    context["error"] = "Suggestions are unavailable or invalid. Please try again later. You can still use the Task board."
                else:
                    if not tasks:
                        context["error"] = "No tasks were suggested. Try describing the responsibilities more clearly."
                    else:
                        workspace = form.cleaned_data["workspace"]
                        draft = {"user": request.user.pk, "workspace": workspace.pk,
                                 "count": len(tasks), "nonce": secrets.token_hex(16)}
                        token = signing.dumps(draft, salt=SALT)
                        request.session[DRAFT_KEY] = draft
                        context.update(
                            review=TaskReviewFormSet(
                                initial=tasks, workspace=workspace, membership=fresh
                            ),
                            confirmation=ConfirmationForm(),
                            draft_token=token,
                            workspace=workspace,
                        )
        elif action in {"save", "breakdown"}:
            token = request.POST.get("draft_token", "")
            try:
                draft = signing.loads(token, salt=SALT, max_age=3600)
                if draft != request.session.get(DRAFT_KEY) or draft["user"] != request.user.pk or draft["workspace"] != selected.workspace_id:
                    raise signing.BadSignature()
                membership = Membership.objects.select_related("workspace").get(
                    user=request.user, workspace_id=draft["workspace"], is_active=True, user__is_active=True)
            except (signing.BadSignature, KeyError, Membership.DoesNotExist):
                context["error"] = "This review expired or household access changed. Please organize your tasks again."
            else:
                review = TaskReviewFormSet(
                    request.POST, workspace=membership.workspace, membership=membership
                )
                confirmation = ConfirmationForm(request.POST)
                context.update(review=review, confirmation=confirmation, draft_token=token,
                               workspace=membership.workspace)
                valid = review.is_valid()
                confirmed = confirmation.is_valid() if action == "save" else False
                if review.total_form_count() != draft["count"]:
                    context["error"] = "The review changed unexpectedly. Please organize your tasks again."
                elif action == "breakdown" and valid:
                    fresh_household(request)
                    try:
                        index = int(request.POST["breakdown_index"])
                        if not 0 <= index < len(review.forms) or review.forms[index].cleaned_data.get("DELETE"):
                            raise ValueError()
                        task = review.forms[index].cleaned_data
                        description = suggest_steps(task["title"], task["description"])
                        edited = request.POST.copy()
                        edited[f"form-{index}-description"] = description
                        edited.pop("confirm", None)
                        context["review"] = TaskReviewFormSet(
                            edited, workspace=membership.workspace, membership=membership
                        )
                        context["confirmation"] = ConfirmationForm()
                        context["review_notice"] = "Suggested steps added for review. Nothing was saved."
                    except Exception:
                        context["error"] = "Task breakdown is unavailable or invalid. Your edits are preserved; you can still save without steps."
                elif valid and confirmed:
                    try:
                        with transaction.atomic():
                            # Recheck membership inside the save transaction.
                            Workspace.objects.select_for_update().get(pk=membership.workspace_id)
                            actor = Membership.objects.select_for_update(of=('self',)).get(
                                pk=membership.pk, user=request.user,
                                workspace_id=draft["workspace"], is_active=True, user__is_active=True)
                            count = 0
                            for form in review.forms:
                                if form.cleaned_data.get("DELETE"):
                                    continue
                                task = form.save(commit=False)
                                task.workspace = actor.workspace
                                task.created_by_membership = actor
                                assignee = form.cleaned_data.get("assignee")
                                create_task_with_schedule(
                                    task=task,
                                    due_at=form.cleaned_data.get("due_at"),
                                    assignee=assignee,
                                    proposed_by=actor if assignee is not None else None,
                                )
                                count += 1
                    except (IntegrityError, Membership.DoesNotExist):
                        context["error"] = "Tasks could not be saved because a title or household access changed. Nothing was saved. Please review or start again."
                    else:
                        request.session.pop(DRAFT_KEY, None)
                        messages.success(request, f"Saved {count} approved task(s) to {membership.workspace.name}.")
                        return redirect("task_forms:board")
        else:
            context["error"] = "Choose Organize My Tasks or confirm your reviewed tasks."
    context["has_workspaces"] = context["input_form"].fields["workspace"].queryset.exists()
    return render(request, "tasks/ai_brain_dump.html", context)
