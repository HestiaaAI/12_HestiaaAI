import hashlib
import re
import secrets
from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from households.models import Membership, Workspace

from .models import ApartmentInvite, BuildingCommunity, CommunityChatMessage, CommunityHousehold, CommunityPost, PostParticipation


class CommunityError(Exception):
    pass


def _active_actor(actor):
    try:
        return Membership.objects.select_related("workspace", "user").get(
            pk=actor.pk, workspace_id=actor.workspace_id, user_id=actor.user_id,
            is_active=True, user__is_active=True,
        )
    except (Membership.DoesNotExist, AttributeError):
        raise PermissionDenied("An active household membership is required.")


def resident_connection(actor):
    actor = _active_actor(actor)
    try:
        connection = CommunityHousehold.objects.select_related("community").get(
            workspace_id=actor.workspace_id, is_active=True, community__is_active=True,
        )
    except CommunityHousehold.DoesNotExist:
        raise PermissionDenied("This household is not connected to a building community.")
    return actor, connection


@transaction.atomic
@sensitive_variables()
def create_apartment_pass(*, actor, community, apartment_label):
    community = BuildingCommunity.objects.select_for_update().get(pk=community.pk, is_active=True)
    if not getattr(actor, "is_authenticated", False) or (actor.pk != community.manager_id and not actor.is_staff):
        raise PermissionDenied("Only this building's property manager can create apartment passes.")
    apartment_label = (apartment_label or "").strip()[:40]
    if not apartment_label:
        raise ValidationError("Enter an apartment label.")
    raw_token = secrets.token_urlsafe(32)
    invitation = ApartmentInvite.objects.create(
        community=community, apartment_label=apartment_label,
        token_digest=hashlib.sha256(raw_token.encode()).hexdigest(),
        created_by=actor, expires_at=timezone.now() + timedelta(days=14),
    )
    return invitation, raw_token


@transaction.atomic
@sensitive_variables("raw_token")
def claim_apartment_pass(*, actor, raw_token):
    actor = _active_actor(actor)
    if actor.role != Membership.MemberRole.OWNER:
        raise PermissionDenied("Only a current household owner can connect the household.")
    Workspace.objects.select_for_update().get(pk=actor.workspace_id)
    if not isinstance(raw_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", raw_token.strip()):
        raise CommunityError("This apartment pass is invalid or unavailable.")
    digest = hashlib.sha256(raw_token.strip().encode()).hexdigest()
    try:
        invite = ApartmentInvite.objects.select_for_update().select_related("community").get(token_digest=digest)
    except ApartmentInvite.DoesNotExist:
        raise CommunityError("This apartment pass is invalid or unavailable.")
    if invite.claimed_at or invite.claimed_by_id:
        raise CommunityError("This apartment pass has already been used.")
    if not invite.is_active or invite.expires_at <= timezone.now() or not invite.community.is_active:
        raise CommunityError("This apartment pass has expired or been disabled.")
    BuildingCommunity.objects.select_for_update().get(pk=invite.community_id)
    if CommunityHousehold.objects.select_for_update().filter(workspace_id=actor.workspace_id, is_active=True).exists():
        raise CommunityError("This household is already connected to a building community.")
    if CommunityHousehold.objects.filter(
        community_id=invite.community_id, apartment_label=invite.apartment_label, is_active=True,
    ).exists():
        raise CommunityError("This apartment is already connected to a household.")
    connection = CommunityHousehold.objects.create(
        community=invite.community, workspace=actor.workspace,
        apartment_label=invite.apartment_label, joined_by=actor,
    )
    invite.claimed_at = timezone.now()
    invite.claimed_by = actor.workspace
    invite.is_active = False
    invite.save(update_fields=("claimed_at", "claimed_by", "is_active"))
    return connection


@transaction.atomic
def create_post(*, actor, kind, title, body, quantity_details="", event_at=None, location=""):
    actor, connection = resident_connection(actor)
    if kind not in CommunityPost.Kind.values:
        raise ValidationError("Choose a valid post type.")
    title, body = (title or "").strip(), (body or "").strip()
    if not title or not body:
        raise ValidationError("Add a title and message.")
    location = (location or "").strip()
    if kind == CommunityPost.Kind.GATHERING and (event_at is None or not location):
        raise ValidationError("Gatherings need a date, time and location.")
    return CommunityPost.objects.create(
        community=connection.community, household=actor.workspace, author=actor,
        kind=kind, title=title[:120], body=body[:1000],
        quantity_details=(quantity_details or "").strip()[:120], event_at=event_at,
        location=location[:120], host_apartment=connection.apartment_label,
    )


@transaction.atomic
def respond_to_post(*, actor, post, response, contribution=""):
    actor, connection = resident_connection(actor)
    post = CommunityPost.objects.select_for_update().get(pk=post.pk)
    if post.community_id != connection.community_id or post.status != CommunityPost.Status.OPEN:
        raise PermissionDenied("This post is not available to your household.")
    if response not in PostParticipation.Response.values:
        raise ValidationError("Choose a valid response.")
    if response not in {value for value, _ in post.response_choices()}:
        raise ValidationError("That response does not fit this post.")
    result, _ = PostParticipation.objects.update_or_create(
        post=post, member=actor,
        defaults={"response": response, "contribution": (contribution or "").strip()[:160]},
    )
    if post.kind == CommunityPost.Kind.REQUEST and response == PostParticipation.Response.BRINGING:
        post.status = CommunityPost.Status.CLOSED
        post.save(update_fields=("status",))
    return result


@transaction.atomic
def send_chat_message(*, actor, post, message):
    actor, connection = resident_connection(actor)
    post = CommunityPost.objects.select_for_update().get(pk=post.pk)
    if post.community_id != connection.community_id or post.kind != CommunityPost.Kind.GATHERING:
        raise PermissionDenied("This event room is not available to your household.")
    if post.status != CommunityPost.Status.OPEN:
        raise PermissionDenied("This event chat is closed.")
    message = (message or "").strip()
    if not message:
        raise ValidationError("Write a message first.")
    return CommunityChatMessage.objects.create(post=post, author=actor, message=message[:500])
