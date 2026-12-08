"""Opt-in demo data for an existing household named WestQuad Apts.

Does not create a household, does not touch other households, and is not
part of app startup. Run only against the database that already has that home.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import uuid4

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from community.models import BuildingCommunity, CommunityHousehold, CommunityPost, PostParticipation
from community.services import create_post, respond_to_post
from expenses.bill_tasks import sync_bill_task
from expenses.models import Expense, PurchaseItem, RecurringBill
from expenses.purchases import create_item
from expenses.services import request_payment, save_expense
from households.models import (
    HouseEvent,
    HouseRule,
    HouseStatus,
    Membership,
    ThermostatPreference,
    UserAvatar,
    Workspace,
)
from inventory.models import GroceryBatch
from workflows.models import Task
from workflows.task_workflow import create_task_with_schedule

HOUSEHOLD_NAME = "WestQuad Apts"
PASSWORD = "WestQuadApts2026!"
ROOMMATES = (
    ("maya.westquad", "Maya", "Chen", "Maya", "maya.westquad@example.com"),
    ("jordan.westquad", "Jordan", "Patel", "Jordan", "jordan.westquad@example.com"),
    ("riley.westquad", "Riley", "Okeke", "Riley", "riley.westquad@example.com"),
)
DEMO_EXPENSES = (
    "WestQuad weekly groceries",
    "WestQuad internet",
    "WestQuad Friday noodles",
)
DEMO_TASKS = (
    "Clean the kitchen",
    "Take out recycling",
    "Buy a bathroom plunger",
    "Pay rent",
    "Pick up oat milk",
)
DEMO_BILLS = ("WestQuad rent", "WestQuad internet bill")
DEMO_GROCERIES = ("Oat milk", "Bananas", "Rice", "Frozen berries", "Hand soap")
DEMO_EVENTS = ("Cousins visiting", "Quiet hours before midterms")
DEMO_RULES = ("Kitchen close",)


class Command(BaseCommand):
    help = "Add three roommates and demo rows to the existing WestQuad Apts household only."

    def add_arguments(self, parser):
        parser.add_argument("--household", default=HOUSEHOLD_NAME)
        parser.add_argument("--password", default=PASSWORD)
        parser.add_argument(
            "--reset-demo-data",
            action="store_true",
            help="Replace this household's previous WestQuad demo rows. Does not delete other homes.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        name = (options["household"] or "").strip()
        password = options["password"]
        home = Workspace.objects.filter(name__iexact=name).order_by("workspace_id").first()
        if home is None:
            raise CommandError(
                f"No household named {name!r} exists in this database. "
                "This command never creates a household. Run it on the database "
                "where you already created WestQuad Apts."
            )
        if Workspace.objects.filter(name__iexact=name).count() > 1:
            raise CommandError(f"More than one household is named {name!r}; refusing to guess.")

        owner = (
            Membership.objects.select_related("user")
            .filter(workspace=home, is_active=True, role=Membership.MemberRole.OWNER, user__is_active=True)
            .order_by("pk")
            .first()
        )
        if owner is None or owner.user_id is None:
            raise CommandError(f"{home.name} has no active owner account.")

        roommates = [self._ensure_roommate(home, spec, password) for spec in ROOMMATES]
        members = [owner, *roommates]
        maya, jordan, riley = roommates

        already = Expense.objects.filter(workspace=home, title=DEMO_EXPENSES[0]).exists()
        if already and not options["reset_demo_data"]:
            self._print_creds(home, owner, password)
            self.stdout.write("Demo rows already present. Re-run with --reset-demo-data to refresh them.")
            return

        if options["reset_demo_data"]:
            self._clear_demo_rows(home)

        today = timezone.localdate()
        now = timezone.now()

        if not home.weather_location:
            home.weather_location = "Champaign, Illinois"
            home.save(update_fields=["weather_location", "updated_at"])

        for member, ranges in (
            (owner, (68, 74, 62, 68)),
            (maya, (70, 76, 64, 70)),
            (jordan, (66, 72, 60, 66)),
            (riley, (69, 75, 63, 69)),
        ):
            ThermostatPreference.objects.update_or_create(
                membership=member,
                defaults={
                    "day_min": ranges[0],
                    "day_max": ranges[1],
                    "night_min": ranges[2],
                    "night_max": ranges[3],
                },
            )

        for name, qty, unit, storage, days in [
            ("Oat milk", "2", "carton", GroceryBatch.Storage.FRIDGE, 3),
            ("Bananas", "1", "bunch", GroceryBatch.Storage.PANTRY, 2),
            ("Rice", "1", "bag", GroceryBatch.Storage.PANTRY, 90),
            ("Frozen berries", "1", "bag", GroceryBatch.Storage.FREEZER, 60),
            ("Hand soap", "2", "bottle", GroceryBatch.Storage.PANTRY, 120),
        ]:
            GroceryBatch.objects.create(
                workspace=home,
                name=name,
                quantity=Decimal(qty),
                unit=unit,
                storage=storage,
                expires_on=today + timedelta(days=days),
                use_by_source=GroceryBatch.DateSource.ENTERED,
                state=GroceryBatch.State.ACTIVE,
            )

        create_item(owner, "Rice", 1, "household")
        create_item(maya, "Oat milk", 2, "household")
        create_item(riley, "Hand soap", 1, "household")

        n = len(members)
        for title, amount, category, days_ago, note in [
            (DEMO_EXPENSES[0], 1988, "groceries", 2, "Shared grocery run"),
            (DEMO_EXPENSES[1], 6400, "bills", 5, "Split four ways"),
            (DEMO_EXPENSES[2], 3600, "social", 1, "Late noodles after studio"),
        ]:
            base, remainder = divmod(amount, n)
            shares = {member.pk: base + (index < remainder) for index, member in enumerate(members)}
            save_expense(
                owner,
                {
                    "title": title,
                    "amount": Decimal(amount) / 100,
                    "paid_by": owner,
                    "date": today - timedelta(days=days_ago),
                    "category": category,
                    "note": note,
                    "split_method": "equal",
                },
                shares,
                uuid4(),
            )

        request_payment(maya, owner, 500, "Venmo after the grocery run", uuid4())

        for title, amount, icon, days, payer in [
            (DEMO_BILLS[0], 180000, "rent", 1, owner),
            (DEMO_BILLS[1], 6400, "internet", 8, jordan),
        ]:
            bill = RecurringBill.objects.create(
                workspace=home,
                title=title,
                amount_cents=amount,
                category="bills",
                paid_by=payer,
                created_by=owner,
                next_due=today + timedelta(days=days),
                frequency="monthly",
                icon=icon,
                reminder_days=3,
                reminders_enabled=True,
                anchor_day=(today + timedelta(days=days)).day,
                active=True,
            )
            bill.participants.set(members)
            sync_bill_task(bill)

        task_specs = [
            ("Clean the kitchen", "Counters, sink, and stovetop.", Task.TaskType.CHORE, Task.Priority.HIGH, "Kitchen", maya, 0, time(18, 0)),
            ("Take out recycling", "Blue bin to the curb.", Task.TaskType.CHORE, Task.Priority.MEDIUM, "Hallway", jordan, 0, time(20, 0)),
            ("Buy a bathroom plunger", "First-floor bathroom drain.", Task.TaskType.MAINTENANCE, Task.Priority.HIGH, "Bathroom", riley, 1, time(12, 0)),
            ("Pay rent", "Due at the start of the month.", Task.TaskType.DEADLINE, Task.Priority.URGENT, "", owner, 1, time(9, 0)),
            ("Pick up oat milk", "Fridge is almost out.", Task.TaskType.SHOPPING, Task.Priority.HIGH, "WestQuad Market", maya, 1, time(17, 30)),
        ]
        for title, description, task_type, priority, location, assignee, day_offset, due_clock in task_specs:
            if Task.objects.filter(workspace=home, title=title).exists():
                continue
            due_at = timezone.make_aware(datetime.combine(today + timedelta(days=day_offset), due_clock))
            create_task_with_schedule(
                task=Task(
                    workspace=home,
                    created_by_membership=owner,
                    title=title,
                    description=description,
                    task_type=task_type,
                    priority=priority,
                    default_location=location,
                ),
                due_at=due_at,
                assignee=assignee,
                proposed_by=owner,
            )

        HouseEvent.objects.create(
            workspace=home,
            created_by=maya,
            title=DEMO_EVENTS[0],
            kind=HouseEvent.Kind.GUESTS,
            starts_at=now + timedelta(days=2, hours=18),
            ends_at=now + timedelta(days=3, hours=12),
            location="Living room",
            notes="Two cousins, Friday–Saturday.",
        )
        HouseEvent.objects.create(
            workspace=home,
            created_by=jordan,
            title=DEMO_EVENTS[1],
            kind=HouseEvent.Kind.QUIET,
            starts_at=now + timedelta(days=4, hours=21),
            ends_at=now + timedelta(days=5, hours=8),
            location="Whole apt",
            notes="Riley has an 8am midterm.",
        )
        HouseRule.objects.get_or_create(
            workspace=home,
            title=DEMO_RULES[0],
            defaults={"body": "Wipe the stove and take compost out before bed. Label leftovers."},
        )
        HouseStatus.objects.update_or_create(
            member=riley,
            defaults={
                "message": "At studio until 9 — text if the plunger run can wait.",
                "visibility": "HOUSEHOLD",
                "expires_at": now + timedelta(days=1),
            },
        )

        community, _ = BuildingCommunity.objects.get_or_create(
            name="WestQuad",
            defaults={"address_label": "WestQuad Apts, Champaign", "manager": owner.user, "is_active": True},
        )
        CommunityHousehold.objects.get_or_create(
            workspace=home,
            defaults={
                "community": community,
                "apartment_label": "Apts",
                "joined_by": owner,
                "is_active": True,
            },
        )
        if not CommunityPost.objects.filter(household=home, title="Spare rice cooker").exists():
            offer = create_post(
                actor=owner,
                kind=CommunityPost.Kind.OFFER,
                title="Spare rice cooker",
                body="Clean, works, sitting in the hallway closet if another apt wants it this week.",
                quantity_details="1 cooker",
            )
            respond_to_post(actor=maya, post=offer, response=PostParticipation.Response.INTERESTED, contribution="I can pick up after 6.")
            create_post(
                actor=jordan,
                kind=CommunityPost.Kind.REQUEST,
                title="Need a plunger tonight",
                body="Bathroom drain is slow. Borrowing one for an hour would save a store run.",
                quantity_details="1 plunger",
            )
            create_post(
                actor=riley,
                kind=CommunityPost.Kind.GATHERING,
                title="Hallway study break",
                body="Tea and leftover noodles in the lounge. Bring a mug.",
                event_at=now + timedelta(days=1, hours=19),
                location="WestQuad lounge",
            )

        self._print_creds(home, owner, password)
        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded groceries, shopping, expenses, a pending $5 payment, bills, "
                f"tasks, calendar, thermostat, house life, and community posts in '{home.name}' only."
            )
        )

    def _ensure_roommate(self, home, spec, password):
        username, first, last, display, email = spec
        User = get_user_model()
        user, created = User.objects.get_or_create(
            username=username,
            defaults={"first_name": first, "last_name": last, "email": email},
        )
        user.first_name = first
        user.last_name = last
        user.email = email
        user.set_password(password)
        user.is_active = True
        user.save()
        EmailAddress.objects.update_or_create(
            user=user,
            email=email,
            defaults={"verified": True, "primary": True},
        )
        member, _ = Membership.objects.get_or_create(
            workspace=home,
            user=user,
            defaults={
                "display_name": display,
                "role": Membership.MemberRole.ADULT,
                "is_active": True,
                "can_assign_tasks": True,
                "can_receive_assignments": True,
                "can_manage_sources": False,
            },
        )
        member.display_name = display
        member.role = Membership.MemberRole.ADULT
        member.is_active = True
        member.can_assign_tasks = True
        member.can_receive_assignments = True
        member.save()
        UserAvatar.objects.get_or_create(
            user=user,
            defaults={
                "options": {
                    "skin": "#ce9269" if created else "#f5d0b0",
                    "hair_style": "bob" if display == "Maya" else "fade" if display == "Jordan" else "curls",
                    "face_shape": "oval",
                    "outfit": "hoodie",
                    "mouth": "smile",
                    "hair_color": "#302821",
                    "eyes": "almond",
                    "brows": "soft",
                    "glasses": "none",
                    "facial_hair": "none",
                    "clothes": "#4f7d76",
                    "accessory": "none",
                    "earrings": "none",
                    "background": "#e1ebde",
                }
            },
        )
        return member

    def _clear_demo_rows(self, home):
        from expenses.models import PurchaseClaim, Settlement

        Settlement.objects.filter(workspace=home, note__icontains="grocery run").delete()
        Expense.objects.filter(workspace=home, title__in=DEMO_EXPENSES).delete()
        RecurringBill.objects.filter(workspace=home, title__in=DEMO_BILLS).delete()
        PurchaseClaim.objects.filter(item__workspace=home, item__name__in=("Rice", "Oat milk", "Hand soap")).delete()
        PurchaseItem.objects.filter(workspace=home, name__in=("Rice", "Oat milk", "Hand soap")).delete()
        GroceryBatch.objects.filter(workspace=home, name__in=DEMO_GROCERIES).delete()
        Task.objects.filter(workspace=home, title__in=DEMO_TASKS).delete()
        Task.objects.filter(workspace=home, title__in=[f"Pay {title}" for title in DEMO_BILLS]).delete()
        HouseEvent.objects.filter(workspace=home, title__in=DEMO_EVENTS).delete()
        HouseRule.objects.filter(workspace=home, title__in=DEMO_RULES).delete()
        CommunityPost.objects.filter(household=home).delete()

    def _print_creds(self, home, owner, password):
        self.stdout.write(self.style.SUCCESS(f"Household: {home.name} (id {home.pk})"))
        self.stdout.write(f"Existing owner left unchanged: {owner.display_name} / {owner.user.username}")
        self.stdout.write("New roommate logins (email or username):")
        for username, first, last, display, email in ROOMMATES:
            self.stdout.write(f"  {display:8}  {email:32}  {username:18}  {password}")
        self.stdout.write("Select WestQuad Apts after login if more than one household is listed.")
