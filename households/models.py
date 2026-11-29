from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


TEMPERATURE_VALIDATORS = [MinValueValidator(55), MaxValueValidator(85)]


class Workspace(models.Model):
    simplify_debts = models.BooleanField(default=True)

    """
    Represents one household or team using Hestia.

    It exists as the main container for members, documents,
    inventory records, tasks, and other Hestia data.
    """

    class WorkspaceType(models.TextChoices):
        HOUSEHOLD = "HOUSEHOLD", "Household"
        TEAM = "TEAM", "Team"

    workspace_id = models.AutoField(primary_key=True)

    name = models.CharField(max_length=120)
    workspace_type = models.CharField(
        max_length=30,
        choices=WorkspaceType.choices,
        default=WorkspaceType.HOUSEHOLD,
    )
    timezone = models.CharField(
        max_length=50,
        default="America/Chicago",
    )

    weather_location = models.CharField(max_length=80, blank=True)

    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        through="Membership",
        related_name="hestia_workspaces",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Membership(models.Model):
    """
    Represents a person's membership in a Hestia workspace.

    It connects a Django user to a workspace and stores the
    member's display name, household role, permissions, and status.
    """

    class MemberRole(models.TextChoices):
        OWNER = "OWNER", "Owner"
        ADULT = "ADULT", "Roommate"
        CHILD = "CHILD", "Child"
        CAREGIVER = "CAREGIVER", "Caregiver"
        LIMITED = "LIMITED", "Limited"
        OTHER = "OTHER", "Other"

    membership_id = models.AutoField(primary_key=True)

    workspace = models.ForeignKey(
        Workspace,
        on_delete=models.CASCADE,
        related_name="memberships",
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="hestia_memberships",
    )

    display_name = models.CharField(max_length=100)
    role = models.CharField(
        max_length=30,
        choices=MemberRole.choices,
        default=MemberRole.ADULT,
    )

    can_manage_sources = models.BooleanField(default=False)
    can_assign_tasks = models.BooleanField(default=False)
    can_receive_assignments = models.BooleanField(default=True)

    joined_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["workspace__name", "display_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["workspace", "user"],
                name="unique_user_membership_per_workspace",
            )
        ]

    def __str__(self):
        return f"{self.display_name} - {self.workspace.name}"

class HouseholdInvitation(models.Model):
    """Digest-only, email-bound grant; raw tokens are never persisted."""
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name='invitations')
    email = models.EmailField(max_length=254)
    token_digest = models.CharField(max_length=64, unique=True)
    request_digest = models.CharField(max_length=64, unique=True, null=True, blank=True, editable=False)
    invited_by = models.ForeignKey(Membership, on_delete=models.SET_NULL, null=True, related_name='issued_invitations')
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='accepted_household_invitations')
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['workspace', 'email'], name='household_invite_email_idx')]

    @property
    def status(self):
        from django.utils import timezone
        if self.revoked_at:
            return 'revoked'
        if self.accepted_at:
            return 'accepted'
        return 'expired' if self.expires_at <= timezone.now() else 'pending'

    def __str__(self):
        return f'Household invitation {self.pk}'


class ThermostatPreference(models.Model):
    membership = models.OneToOneField(Membership, on_delete=models.CASCADE)
    day_min = models.PositiveSmallIntegerField(validators=TEMPERATURE_VALIDATORS)
    day_max = models.PositiveSmallIntegerField(validators=TEMPERATURE_VALIDATORS)
    night_min = models.PositiveSmallIntegerField(validators=TEMPERATURE_VALIDATORS)
    night_max = models.PositiveSmallIntegerField(validators=TEMPERATURE_VALIDATORS)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(day_min__lte=models.F("day_max")),
                name="thermostat_day_range_order",
            ),
            models.CheckConstraint(
                condition=models.Q(night_min__lte=models.F("night_max")),
                name="thermostat_night_range_order",
            ),
        ]


class UserAvatar(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="hestia_avatar")
    options = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)


class SharingCircle(models.Model):
    class Visibility(models.TextChoices):
        ONLY_ME = "ONLY_ME", "Only me"
        SELECTED = "SELECTED", "Selected roommates"
        HOUSEHOLD = "HOUSEHOLD", "Everyone in the household"

    workspace = models.ForeignKey(Workspace, on_delete=models.PROTECT, related_name="sharing_circles")
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, null=True, blank=True)
    name = models.CharField(max_length=120)
    visibility = models.CharField(max_length=10, choices=Visibility.choices)
    version = models.PositiveIntegerField(default=1)
    selected_readers = models.ManyToManyField(Membership, blank=True, related_name="selected_circles")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["workspace"],
                condition=models.Q(visibility="HOUSEHOLD"),
                name="one_household_circle_per_workspace",
            ),
            models.CheckConstraint(
                condition=models.Q(visibility="HOUSEHOLD") | models.Q(
                    visibility__in=["ONLY_ME", "SELECTED"], created_by__isnull=False,
                ),
                name="restricted_circle_requires_creator",
            ),
        ]


class HouseEvent(models.Model):
    class Kind(models.TextChoices):
        GUESTS = 'guests', 'Guests staying over'
        PARTY = 'party', 'Party / gathering'
        QUIET = 'quiet', 'Quiet hours'
        MAINTENANCE = 'maintenance', 'Maintenance visit'
        AWAY = 'away', 'Out of town'
        OTHER = 'other', 'Other'

    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name='calendar_events')
    created_by = models.ForeignKey(Membership, on_delete=models.SET_NULL, null=True, related_name='calendar_events')
    title = models.CharField(max_length=120)
    kind = models.CharField(max_length=20, choices=Kind.choices)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    location = models.CharField(max_length=160, blank=True)
    notes = models.TextField(max_length=2000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['starts_at', 'pk']
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at')), name='house_event_positive_duration')]
        indexes = [models.Index(fields=['workspace', 'starts_at'], name='house_event_start_idx')]


class HouseRule(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE)
    title = models.CharField(max_length=100)
    body = models.TextField(max_length=2000)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)


class RuleAcknowledgment(models.Model):
    rule = models.ForeignKey(HouseRule, on_delete=models.CASCADE)
    member = models.ForeignKey(Membership, on_delete=models.CASCADE)
    version = models.PositiveIntegerField()
    acknowledged_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['rule', 'member'], name='one_rule_ack_per_member')]


class HouseStatus(models.Model):
    member = models.OneToOneField(Membership, on_delete=models.CASCADE)
    message = models.CharField(max_length=160)
    visibility = models.CharField(max_length=10, choices=SharingCircle.Visibility.choices)
    readers = models.ManyToManyField(Membership, related_name='shared_house_statuses', blank=True)
    expires_at = models.DateTimeField()


class GuestConcern(models.Model):
    event = models.ForeignKey(HouseEvent, on_delete=models.CASCADE)
    member = models.ForeignKey(Membership, on_delete=models.CASCADE)
    message = models.TextField(max_length=1000)
    created_at = models.DateTimeField(auto_now_add=True)


class HouseHelpOffer(models.Model):
    offered_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name='house_help_offered')
    recipient = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name='house_help_received')
    event = models.ForeignKey(HouseEvent, on_delete=models.CASCADE, null=True, blank=True)
    occurrence = models.ForeignKey('workflows.TaskOccurrence', on_delete=models.CASCADE, null=True, blank=True)
    assignment_id_snapshot = models.PositiveIntegerField(null=True, blank=True)
    message = models.CharField(max_length=240)
    state = models.CharField(max_length=10, choices=[('pending','Pending'),('accepted','Accepted'),('declined','Declined')], default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
