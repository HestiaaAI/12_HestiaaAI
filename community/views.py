from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from households.context import require_household
from households.models import Membership

from .forms import ApartmentPassForm, BuildingForm, CommunityPostForm, NewPassForm, ResponseForm
from .models import BuildingCommunity, CommunityHousehold, CommunityPost
from .services import CommunityError, claim_apartment_pass, create_apartment_pass, create_post, resident_connection, respond_to_post


def _connection_for(actor):
    return CommunityHousehold.objects.select_related("community").filter(
        workspace_id=actor.workspace_id, is_active=True, community__is_active=True,
    ).first()


@login_required
@require_GET
def home(request):
    if request.active_membership is None and (
        request.user.is_staff or BuildingCommunity.objects.filter(manager=request.user, is_active=True).exists()
    ):
        return redirect("community:manage")
    actor = require_household(request)
    connection = _connection_for(actor)
    if connection is None:
        return render(request, "community/join.html", {"form": ApartmentPassForm(), "actor": actor})
    posts = CommunityPost.objects.filter(community=connection.community).select_related(
        "author", "author__user", "household"
    ).prefetch_related("responses", "responses__member", "responses__member__user")
    return render(request, "community/home.html", {
        "actor": actor, "connection": connection, "posts": posts,
        "post_form": CommunityPostForm(), "response_form": ResponseForm(),
        "connected_count": connection.community.connected_households.filter(is_active=True).count(),
    })


@login_required
@require_POST
def join(request):
    actor = require_household(request)
    form = ApartmentPassForm(request.POST)
    if form.is_valid():
        try:
            connection = claim_apartment_pass(actor=actor, raw_token=form.cleaned_data["apartment_pass"])
        except (CommunityError, PermissionDenied) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Welcome to {connection.community.name}.")
    return redirect("community:home")


@login_required
@require_POST
def new_post(request):
    actor = require_household(request)
    form = CommunityPostForm(request.POST)
    if form.is_valid():
        create_post(actor=actor, **form.cleaned_data)
        messages.success(request, "Your neighbor note is live.")
    else:
        messages.error(request, "Check the post details and try again.")
    return redirect("community:home")


@login_required
@require_POST
def respond(request, post_id):
    actor = require_household(request)
    post = get_object_or_404(CommunityPost, pk=post_id)
    form = ResponseForm(request.POST)
    if form.is_valid():
        respond_to_post(actor=actor, post=post, **form.cleaned_data)
        messages.success(request, "Your response was added.")
    return redirect("community:home")


@login_required
@require_POST
def close_post(request, post_id):
    actor, connection = resident_connection(require_household(request))
    post = get_object_or_404(CommunityPost, pk=post_id, community=connection.community)
    if post.author_id != actor.pk:
        raise PermissionDenied("Only the author can close this post.")
    post.status = CommunityPost.Status.CLOSED
    post.save(update_fields=("status",))
    messages.success(request, "Post closed. It remains in the building history.")
    return redirect("community:home")


@login_required
@require_POST
def leave(request):
    actor = require_household(request)
    if actor.role != Membership.MemberRole.OWNER:
        raise PermissionDenied("Only a current household owner can disconnect the household.")
    connection = get_object_or_404(CommunityHousehold, workspace_id=actor.workspace_id, is_active=True)
    connection.is_active = False
    connection.save(update_fields=("is_active",))
    messages.success(request, "Your household left the building community. Private household data was unchanged.")
    return redirect("community:home")


@login_required
@require_GET
def manage(request):
    communities = BuildingCommunity.objects.filter(manager=request.user) if not request.user.is_staff else BuildingCommunity.objects.all()
    return render(request, "community/manage.html", {
        "communities": communities.prefetch_related("connected_households", "connected_households__workspace"),
        "building_form": BuildingForm(), "pass_form": NewPassForm(),
    })


@login_required
@user_passes_test(lambda user: user.is_staff)
@require_POST
def create_building(request):
    form = BuildingForm(request.POST)
    if form.is_valid():
        manager = get_object_or_404(get_user_model(), username=form.cleaned_data["manager_username"], is_active=True)
        BuildingCommunity.objects.create(name=form.cleaned_data["name"], address_label=form.cleaned_data["address_label"], manager=manager)
        messages.success(request, "Building community created and assigned.")
    return redirect("community:manage")


@login_required
@require_POST
def new_pass(request):
    form = NewPassForm(request.POST)
    if not form.is_valid():
        raise ValidationError("Enter an apartment label.")
    community = get_object_or_404(BuildingCommunity, pk=form.cleaned_data["community_id"])
    invitation, raw = create_apartment_pass(actor=request.user, community=community, apartment_label=form.cleaned_data["apartment_label"])
    communities = BuildingCommunity.objects.filter(manager=request.user) if not request.user.is_staff else BuildingCommunity.objects.all()
    return render(request, "community/manage.html", {
        "communities": communities.prefetch_related("connected_households", "connected_households__workspace"),
        "building_form": BuildingForm(), "pass_form": NewPassForm(),
        "new_pass": raw, "new_pass_apartment": invitation.apartment_label,
    })


@login_required
@require_POST
def remove_household(request, connection_id):
    connection = get_object_or_404(CommunityHousehold.objects.select_related("community"), pk=connection_id, is_active=True)
    if request.user.pk != connection.community.manager_id and not request.user.is_staff:
        raise PermissionDenied("Only the property manager can remove an apartment.")
    connection.is_active = False
    connection.save(update_fields=("is_active",))
    messages.success(request, "Apartment access was removed.")
    return redirect("community:manage")
