from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from households.models import Membership, Workspace
from inventory.expiry import household_today
from inventory.models import GroceryBatch
from workflows.models import Task, TaskOccurrence


class GroceryTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home = Workspace.objects.create(name="Maple House")
        users = get_user_model().objects
        cls.owner = users.create_user(username="sam")
        cls.roommate = users.create_user(username="alex")
        cls.outsider = users.create_user(username="taylor")
        for user in (cls.owner, cls.roommate):
            Membership.objects.create(workspace=cls.home, user=user, display_name=user.username)
        other = Workspace.objects.create(name="Other House")
        Membership.objects.create(workspace=other, user=cls.outsider, display_name="Taylor")
        cls.today = household_today(cls.home)

    def url(self, page, batch=None):
        args = [self.home.pk]
        if batch:
            args.append(batch.pk)
        return reverse(f"groceries:{page}", args=args)

    def add(self, day, quantity="1"):
        return self.client.post(self.url("add"), {
            "name": "Whole milk", "quantity": quantity, "unit": "carton",
            "storage": "fridge", "expires_on": day.isoformat(),
        })

class GroceryWorkflowTests(GroceryTestCase):
    def test_roommates_share_distinct_batches_and_can_edit_or_close_them(self):
        self.client.force_login(self.owner)
        self.assertRedirects(self.add(self.today + timedelta(days=1)), self.url("workspace"))
        self.assertRedirects(self.add(self.today + timedelta(days=8)), self.url("workspace"))
        self.assertContains(self.add(self.today, quantity="0"), "greater than or equal")
        first, second = GroceryBatch.objects.order_by("expires_on")
        self.client.force_login(self.roommate)
        page = self.client.get(self.url("workspace"))
        self.assertContains(page, "Due within 3 days")
        self.assertContains(page, "<h3>Whole milk</h3>", count=1, html=True)
        self.assertContains(page, "2 batches")
        form = self.client.get(self.url("edit", first))
        self.assertContains(form, first.expires_on.isoformat())
        self.client.post(self.url("edit", first), {
            "name": first.name, "quantity": "0.5", "unit": first.unit, "storage": first.storage,
            "expires_on": first.expires_on.isoformat(),
        })
        first.refresh_from_db()
        self.assertEqual(str(first.quantity), "0.500")
        self.assertEqual(self.client.get(self.url("close", first)).status_code, 405)
        self.client.post(self.url("close", first), {"state": "consumed"})
        self.client.post(self.url("close", first), {"state": "discarded"})
        self.client.post(self.url("close", second), {"state": "discarded"})
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.state, "consumed")
        self.assertEqual(second.state, "discarded")

    def test_group_consumes_dated_batches_first_and_rejects_replays(self):
        self.client.force_login(self.owner)
        self.add(self.today + timedelta(days=8), "3")
        self.add(self.today + timedelta(days=1), "1")
        undated = GroceryBatch.objects.create(
            workspace=self.home, name="whole  milk", unit="carton", quantity=4,
        )
        other_unit = GroceryBatch.objects.create(
            workspace=self.home, name="Whole milk", unit="liter", quantity=5,
        )
        first, later = GroceryBatch.objects.filter(expires_on__isnull=False).order_by("expires_on")
        page = self.client.get(self.url("workspace"))
        group = page.context["stock_groups"][0]
        self.assertEqual([batch.pk for batch in group.batches], [first.pk, later.pk, undated.pk])
        self.assertEqual(group.quantity, 8)
        data = {"quantity": "2.5", "revision": group.revision}
        self.assertRedirects(self.client.post(self.url("consume", first), data), self.url("workspace"))
        self.assertRedirects(self.client.post(self.url("consume", first), data), self.url("workspace"))
        for batch in (first, later, undated, other_unit):
            batch.refresh_from_db()
        self.assertEqual(first.state, "consumed")
        self.assertEqual(later.quantity, 1.5)
        self.assertEqual(later.expires_on, self.today + timedelta(days=8))
        self.assertEqual(undated.quantity, 4)
        self.assertEqual(other_unit.quantity, 5)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.post(self.url("consume", later), data).status_code, 404)

    def test_choose_later_batch_preserves_older_quantity_and_date(self):
        self.client.force_login(self.owner)
        early_day = self.today + timedelta(days=1)
        later_day = self.today + timedelta(days=8)
        self.add(early_day, "2")
        self.add(later_day, "3")
        early, later = GroceryBatch.objects.order_by("expires_on")
        group = self.client.get(self.url("workspace")).context["stock_groups"][0]
        data = {"quantity": "1", "revision": group.revision, "batch": later.pk}
        self.client.post(self.url("consume", early), data)
        early.refresh_from_db(); later.refresh_from_db()
        self.assertEqual((early.quantity, early.expires_on), (2, early_day))
        self.assertEqual((later.quantity, later.expires_on), (2, later_day))
        self.client.post(self.url("consume", early), data)
        later.refresh_from_db()
        self.assertEqual(later.quantity, 2)
        group = self.client.get(self.url("workspace")).context["stock_groups"][0]
        self.client.post(self.url("consume", early), {"quantity": "1", "revision": group.revision, "batch": 999999})
        early.refresh_from_db(); later.refresh_from_db()
        self.assertEqual((early.quantity, later.quantity), (2, 2))

    @patch("inventory.grocery_ai.meal_idea", return_value="Use the milk to make pancakes.")
    def test_suggestion_is_explicitly_approved_and_private(self, model):
        self.client.force_login(self.owner)
        self.add(self.today - timedelta(days=1))
        self.add(self.today)
        draft = self.client.post(self.url("suggest"))
        self.assertContains(draft, "Use the milk to make pancakes.")
        self.assertEqual([batch.expires_on for batch in model.call_args.args[0]], [self.today])
        self.assertFalse(Task.objects.exists())
        token = draft.context["suggestion_token"]
        self.client.force_login(self.roommate)
        self.client.post(self.url("approve"), {"suggestion": token})
        self.assertFalse(Task.objects.exists())
        self.client.force_login(self.owner)
        self.client.post(self.url("approve"), {"suggestion": token})
        self.client.post(self.url("approve"), {"suggestion": token})
        task = Task.objects.get()
        self.assertEqual(TaskOccurrence.objects.filter(task=task).count(), 1)
        self.client.force_login(self.roommate)
        self.assertContains(self.client.get(task.get_absolute_url()), "Use the milk to make pancakes.")
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.url("workspace")).status_code, 404)
        self.assertEqual(self.client.get(task.get_absolute_url()).status_code, 404)
        self.assertNotContains(self.client.get(reverse("task_forms:board")), task.title)

    @patch("inventory.grocery_ai.meal_idea", return_value="Use the milk to make pancakes.")
    def test_changed_stock_invalidates_draft_and_expiry_command_uses_same_window(self, model):
        self.client.force_login(self.owner)
        self.add(self.today + timedelta(days=3))
        self.add(self.today + timedelta(days=4))
        self.add(self.today - timedelta(days=1))
        report = StringIO()
        call_command("check_grocery_expiry", stdout=report)
        self.assertIn("1 past date, 1 due soon", report.getvalue())
        draft = self.client.post(self.url("suggest")).context["suggestion_token"]
        batch = GroceryBatch.objects.get(expires_on=self.today + timedelta(days=3))
        self.client.post(self.url("close", batch), {"state": "consumed"})
        self.assertRedirects(self.client.post(self.url("approve"), {"suggestion": draft}),
                             self.url("workspace"))
        self.assertFalse(Task.objects.exists())


class ReceiptScanTests(GroceryTestCase):
    def test_receipt_review_does_not_save_until_confirmed(self):
        self.client.force_login(self.owner)
        page = self.client.post(self.url("scan"), {
            "action": "review",
            "receipt_text": "2 x WHOLE MILK 5.98\nBANANAS 0.82\n1.12 lb @ $0.73/lb\nTOTAL 6.80\n",
        })
        self.assertContains(page, "WHOLE MILK")
        self.assertContains(page, "BANANAS")
        self.assertEqual(len(page.context["review"].initial), 2)
        self.assertEqual(page.context["review"].initial[1]["quantity"], "1.12")
        self.assertFalse(GroceryBatch.objects.exists())

        data = {
            "action": "save", "form-TOTAL_FORMS": "2", "form-INITIAL_FORMS": "2",
            "review_token": page.context["review_token"],
            "form-0-name": "Whole milk", "form-0-quantity": "2", "form-0-unit": "carton",
            "form-0-storage": "fridge", "form-0-expires_on": self.today.isoformat(),
            "form-1-name": "Bananas", "form-1-quantity": "", "form-1-unit": "lb",
            "form-1-storage": "pantry",
        }
        self.assertContains(self.client.post(self.url("scan"), data), "This field is required.")
        self.assertFalse(GroceryBatch.objects.exists())
        data["form-1-DELETE"] = "on"
        self.assertRedirects(self.client.post(self.url("scan"), data), self.url("workspace"))
        batch = GroceryBatch.objects.get()
        self.assertEqual((batch.workspace, batch.name, batch.expires_on), (self.home, "Whole milk", self.today))
        self.assertEqual(batch.use_by_source, GroceryBatch.DateSource.ENTERED)
        self.assertRedirects(self.client.post(self.url("scan"), data), self.url("workspace"))
        self.assertEqual(GroceryBatch.objects.count(), 1)

    def test_unchanged_receipt_estimate_keeps_provenance_after_review(self):
        self.client.force_login(self.owner)
        review = self.client.post(self.url("scan"), {
            "action": "review", "receipt_text": "Date: 2026-11-12\nMILK 5.98",
        })
        data = {
            "action": "save", "review_token": review.context["review_token"],
            "form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "1",
            "form-0-name": "MILK", "form-0-quantity": "1", "form-0-unit": "item",
            "form-0-storage": "fridge", "form-0-expires_on": "2026-11-19",
        }
        self.client.force_login(self.roommate)
        self.assertContains(self.client.post(self.url("scan"), data), "invalid or expired")
        self.assertFalse(GroceryBatch.objects.exists())
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.post(self.url("scan"), data), self.url("workspace"))
        batch = GroceryBatch.objects.get()
        self.assertEqual(batch.use_by_source, GroceryBatch.DateSource.ESTIMATED)
        self.assertContains(self.client.get(self.url("workspace")), "(estimated)")

    def test_outsider_cannot_scan_for_another_household(self):
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.url("scan")).status_code, 404)
