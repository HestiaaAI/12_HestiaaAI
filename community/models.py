from django.conf import settings
from django.db import models

from households.models import Membership, Workspace


class BuildingCommunity(models.Model):
    name = models.CharField(max_length=120)
    address_label = models.CharField(max_length=180)
    manager = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="managed_building_communities")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "building communities"
        ordering = ("name",)

    def __str__(self):
        return self.name


class ApartmentInvite(models.Model):
    community = models.ForeignKey(BuildingCommunity, on_delete=models.CASCADE, related_name="apartment_invites")
    apartment_label = models.CharField(max_length=40)
    token_digest = models.CharField(max_length=64, unique=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_apartment_invites")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    claimed_at = models.DateTimeField(null=True, blank=True)
    claimed_by = models.ForeignKey(Workspace, on_delete=models.PROTECT, null=True, blank=True, related_name="claimed_apartment_invites")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("community", "apartment_label", "-created_at")


class CommunityHousehold(models.Model):
    community = models.ForeignKey(BuildingCommunity, on_delete=models.PROTECT, related_name="connected_households")
    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT, related_name="community_connections")
    apartment_label = models.CharField(max_length=40)
    joined_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="community_connections_created")
    joined_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ("apartment_label",)
        constraints = [
            models.UniqueConstraint(fields=("community", "apartment_label"), condition=models.Q(is_active=True), name="unique_active_apartment_connection"),
            models.UniqueConstraint(fields=("workspace",), condition=models.Q(is_active=True), name="one_active_community_per_household"),
        ]


class CommunityPost(models.Model):
    class Kind(models.TextChoices):
        OFFER = "OFFER", "Offer something"
        REQUEST = "REQUEST", "Ask neighbors"
        GATHERING = "GATHERING", "Plan a gathering"

    class Status(models.TextChoices):
        OPEN = "OPEN", "Open"
        CLOSED = "CLOSED", "Closed"

    community = models.ForeignKey(BuildingCommunity, on_delete=models.PROTECT, related_name="posts")
    household = models.ForeignKey(Workspace, on_delete=models.PROTECT, related_name="community_posts")
    author = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="community_posts")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    title = models.CharField(max_length=120)
    body = models.TextField(max_length=1000)
    quantity_details = models.CharField(max_length=120, blank=True)
    event_at = models.DateTimeField(null=True, blank=True)
    location = models.CharField(max_length=120, blank=True)
    host_apartment = models.CharField(max_length=40, blank=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-pk")

    def response_choices(self):
        if self.kind == self.Kind.OFFER:
            return (
                (PostParticipation.Response.INTERESTED, "I’d like some"),
                (PostParticipation.Response.JOINING, "I can pick it up"),
            )
        if self.kind == self.Kind.REQUEST:
            return (
                (PostParticipation.Response.BRINGING, "I can bring it"),
                (PostParticipation.Response.INTERESTED, "I may be able to help"),
            )
        return (
            (PostParticipation.Response.JOINING, "I’m joining"),
            (PostParticipation.Response.BRINGING, "I’m joining and bringing something"),
        )

    def response_heading(self):
        return {
            self.Kind.OFFER: "I’d like this",
            self.Kind.REQUEST: "I can help",
            self.Kind.GATHERING: "I’m joining",
        }[self.kind]

    def response_detail_label(self):
        return {
            self.Kind.OFFER: "How much would you like, and when can you collect it?",
            self.Kind.REQUEST: "How can you help?",
            self.Kind.GATHERING: "What will you bring?",
        }[self.kind]


class PostParticipation(models.Model):
    class Response(models.TextChoices):
        INTERESTED = "INTERESTED", "Interested"
        JOINING = "JOINING", "Joining"
        BRINGING = "BRINGING", "Bringing something"

    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, related_name="responses")
    member = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="community_responses")
    response = models.CharField(max_length=12, choices=Response.choices)
    contribution = models.CharField(max_length=160, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("post", "member"), name="one_response_per_member_per_post")]


class CommunityChatMessage(models.Model):
    post = models.ForeignKey(CommunityPost, on_delete=models.CASCADE, related_name="chat_messages")
    author = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="community_chat_messages")
    message = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "pk")
