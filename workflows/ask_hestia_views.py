"""Signed-in page for Ask Hestia: household facts first, handbook fallback."""

import logging

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from households.context import resolve_active_membership
from workflows.ask_hestia_forms import AskHestiaForm
from workflows.services.ask_hestia import AskHestiaError, answer_question
from workflows.services.ask_hestia_household import (
    STATUS_MODEL_UNAVAILABLE,
    answer_from_household,
)


logger = logging.getLogger(__name__)


def _handbook_result(question):
    result = answer_question(question)
    result.setdefault("intent", "handbook")
    result.setdefault("links", [])
    return result


def _error_result(code, message):
    status = STATUS_MODEL_UNAVAILABLE if code == "model_unavailable" else code
    return {
        "status": status,
        "intent": "handbook",
        "answer": message,
        "sources": [],
        "links": [],
        "model_id": None,
        "embedding_model_id": None,
        "latency_seconds": 0.0,
    }


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def ask_hestia_page(request):
    form = AskHestiaForm(request.POST if request.method == "POST" else None)
    membership = resolve_active_membership(request)
    context = {
        "form": form,
        "has_household": membership is not None,
    }
    if request.method == "POST" and form.is_valid():
        question = form.cleaned_data["question"]
        try:
            result = answer_from_household(membership, question)
            if result is None:
                result = _handbook_result(question)
        except AskHestiaError as exc:
            # Keep a safe page: known service codes become stable result statuses.
            context["result"] = _error_result(exc.code, str(exc))
            context["error"] = str(exc)
        except Exception:
            logger.exception("Unexpected Ask Hestia page failure")
            context["error"] = "Ask Hestia is temporarily unavailable. Try again later."
            context["result"] = _error_result(
                "model_unavailable",
                "Ask Hestia is temporarily unavailable. Try again later.",
            )
        else:
            context["result"] = result
    return render(request, "tasks/ask_hestia.html", context)
