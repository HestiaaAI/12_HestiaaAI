"""Party / out-of-stock brain dump plans with reviewable assignments."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from expenses.purchases import create_item
from households.models import Membership, Workspace
from inventory.models import GroceryBatch
from workflows.models import Assignment, Task, TaskOccurrence
from workflows.services.brain_dump_plan import plan_from_brain_dump
from workflows.services.ask_hestia_household import INTENT_PLAN, answer_from_household


@override_settings(HESTIA_BRAIN_DUMP_BACKEND="mock")
class PartyBrainDumpTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.alex = User.objects.create_user(username="party-alex", password="x")
        cls.blake = User.objects.create_user(username="party-blake", password="x")
        cls.home = Workspace.objects.create(name="Party Home")
        cls.alex_m = Membership.objects.create(
            user=cls.alex, workspace=cls.home, display_name="Alex", role="OWNER"
        )
        cls.blake_m = Membership.objects.create(
            user=cls.blake, workspace=cls.home, display_name="Blake"
        )
        cls.text = (
            "There's a party tonight and we're out of food, cups, and trashbags."
        )
        cls.friends_text = (
            "friends are coming over and we gotta get board games, party cups and alcohol"
        )
        # Unrelated household stock must not leak into unrelated party dumps.
        create_item(cls.alex_m, "Milk", 1, "household")
        GroceryBatch.objects.create(
            workspace=cls.home,
            name="Spinach",
            quantity=Decimal("1"),
            unit="bag",
            storage=GroceryBatch.Storage.FRIDGE,
            expires_on=timezone.localdate() + timedelta(days=1),
        )

    def setUp(self):
        self.client.force_login(self.alex)
        session = self.client.session
        session["active_workspace_id"] = str(self.home.pk)
        session.save()
        self.url = reverse("ai_tasks:brain-dump")

    def test_planner_builds_shopping_and_chore_drafts(self):
        planned = plan_from_brain_dump(self.text, membership=self.alex_m)
        titles = [row["title"] for row in planned]
        self.assertTrue(any("Prep the space" in title for title in titles))
        self.assertTrue(any("food" in title.lower() or "grocer" in title.lower() for title in titles))
        self.assertTrue(any("cup" in title.lower() for title in titles))
        self.assertTrue(any("trash" in title.lower() for title in titles))
        self.assertTrue(any(row.get("assignee") for row in planned))

    def test_gotta_get_list_ignores_unrelated_household_stock(self):
        planned = plan_from_brain_dump(self.friends_text, membership=self.alex_m)
        titles = " | ".join(row["title"] for row in planned).lower()
        self.assertIn("board games", titles)
        self.assertIn("party cups", titles)
        self.assertIn("alcohol", titles)
        self.assertIn("prep the space", titles)
        self.assertNotIn("milk", titles)
        self.assertNotIn("spinach", titles)

    def test_board_game_night_prep_plan(self):
        text = "hosting a board game night, help me prep for it"
        planned = plan_from_brain_dump(text, membership=self.alex_m)
        titles = " | ".join(row["title"] for row in planned).lower()
        self.assertIn("game night", titles)
        self.assertIn("board games", titles)
        self.assertIn("cleanup", titles)
        self.assertNotIn("walk the dog", titles)
        self.assertNotIn("mow", titles)
        self.assertNotIn("milk", titles)

    def test_messy_house_cleaning_is_chores_not_shopping(self):
        text = (
            "the house is messy and we gotta get the kitchen, bathroom, "
            "and living room cleaned. We also gotta take the trash out"
        )
        planned = plan_from_brain_dump(text, membership=self.alex_m)
        titles = [row["title"].lower() for row in planned]
        joined = " | ".join(titles)
        self.assertIn("clean the kitchen", titles)
        self.assertIn("clean the bathroom", titles)
        self.assertIn("clean the living room", titles)
        self.assertIn("take out the trash", titles)
        self.assertTrue(all(row["task_type"] == "CHORE" for row in planned))
        self.assertNotIn("buy kitchen", joined)
        self.assertNotIn("buy bathroom", joined)
        self.assertNotIn("buy living room", joined)
        self.assertNotIn("buy take", joined)
        self.assertNotIn("milk", joined)

    def test_generate_review_assign_save(self):
        response = self.client.post(
            self.url,
            {"action": "generate", "workspace": self.home.pk, "text": self.text},
        )
        self.assertContains(response, "Review your tasks")
        self.assertContains(response, "Buy")
        self.assertContains(response, "cups")
        review = response.context["review"]
        data = {
            "action": "save",
            "draft_token": response.context["draft_token"],
            "confirm": "on",
            "form-TOTAL_FORMS": len(review.forms),
            "form-INITIAL_FORMS": len(review.forms),
            "form-MIN_NUM_FORMS": 0,
            "form-MAX_NUM_FORMS": 20,
        }
        for index, form in enumerate(review.forms):
            for key, value in form.initial.items():
                if key == "due_at" and value is not None:
                    data[f"form-{index}-{key}"] = value.strftime("%Y-%m-%dT%H:%M")
                elif key == "assignee" and value is not None:
                    data[f"form-{index}-{key}"] = getattr(value, "pk", value)
                else:
                    data[f"form-{index}-{key}"] = value
        # Keep first shopping task assigned to Blake explicitly.
        data["form-0-assignee"] = str(self.blake_m.pk)
        response = self.client.post(self.url, data)
        self.assertRedirects(response, reverse("task_forms:board"), fetch_redirect_response=False)
        self.assertGreaterEqual(Task.objects.filter(workspace=self.home).count(), 3)
        self.assertTrue(Assignment.objects.filter(offered_to_membership=self.blake_m).exists())
        self.assertTrue(TaskOccurrence.objects.filter(task__workspace=self.home).exists())

    def test_ask_hestia_handoff_preview(self):
        result = answer_from_household(self.alex_m, self.text)
        self.assertEqual(result["intent"], INTENT_PLAN)
        self.assertIn("Organize with AI", result["links"][0]["label"])
        self.assertIn("text=", result["links"][0]["url"])
        self.assertIn("free-form", result["answer"].lower())

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_extracts_every_party_concern(self):
        from unittest.mock import patch

        text = (
            "There's a party tonight and we're out of food, cups, and trash bags. "
            "The kitchen is messy too."
        )
        extract = {
            "tasks": [
                {"title": "Prep for the party", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Get the home ready before the party tonight."},
                {"title": "Buy food", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Buy food for the party."},
                {"title": "Buy cups", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Buy cups for the party."},
                {"title": "Buy trash bags", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Buy trash bags for the party."},
                {"title": "Clean the kitchen", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Clean the messy kitchen."},
            ],
            "error": None,
        }
        with patch("workflows.services.hf_local.extract_tasks", return_value=extract) as mocked:
            with patch("workflows.ai_adapter.plan_from_brain_dump") as planner:
                response = self.client.post(
                    self.url,
                    {"action": "generate", "workspace": self.home.pk, "text": text},
                )
        planner.assert_not_called()
        mocked.assert_called_once()
        self.assertContains(response, "Prep for the party")
        self.assertContains(response, "Buy food")
        self.assertContains(response, "Buy cups")
        self.assertContains(response, "Buy trash bags")
        self.assertContains(response, "Clean the kitchen")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_uses_grounded_model_output(self):
        from unittest.mock import patch

        extract = {
            "tasks": [
                {"title": "Prep for friends", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Get the home ready before friends arrive."},
                {"title": "Buy board games", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Pick up board games."},
                {"title": "Buy party cups", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Pick up cups."},
                {"title": "Buy alcohol", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Pick up alcohol."},
            ],
            "error": None,
        }
        with patch("workflows.services.hf_local.extract_tasks", return_value=extract) as mocked:
            response = self.client.post(
                self.url,
                {"action": "generate", "workspace": self.home.pk, "text": self.friends_text},
            )
        mocked.assert_called_once()
        self.assertEqual(mocked.call_args.args[0], self.friends_text)
        self.assertContains(response, "Buy board games")
        self.assertContains(response, "Buy alcohol")
        self.assertNotContains(response, "Milk")
        self.assertNotContains(response, "Spinach")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_rejects_ungrounded_model_hallucinations(self):
        from unittest.mock import patch

        junk = {
            "tasks": [
                {"title": "Clean garage", "task_type": "CHORE", "priority": "MEDIUM",
                 "description": "Remove all junk from the garage."},
                {"title": "Donate to charity", "task_type": "SHOPPING", "priority": "MEDIUM",
                 "description": "Donate the junk to a local charity."},
            ],
            "error": None,
        }
        recovered = {
            "tasks": [
                {"title": "Buy board games", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Pick up board games."},
                {"title": "Buy party cups", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Pick up cups."},
                {"title": "Buy alcohol", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Pick up alcohol."},
            ],
            "error": None,
        }

        def fake_extract(brain_dump, **kwargs):
            if kwargs.get("complete") or kwargs.get("corrective"):
                return recovered
            return junk

        with patch("workflows.services.hf_local.extract_tasks", side_effect=fake_extract) as mocked:
            with patch("workflows.ai_adapter.plan_from_brain_dump") as planner:
                response = self.client.post(
                    self.url,
                    {"action": "generate", "workspace": self.home.pk, "text": self.friends_text},
                )
        planner.assert_not_called()
        self.assertGreaterEqual(mocked.call_count, 2)
        self.assertContains(response, "Buy board games")
        self.assertContains(response, "Buy party cups")
        self.assertContains(response, "Buy alcohol")
        self.assertNotContains(response, "Clean garage")
        self.assertNotContains(response, "Milk")
        self.assertNotContains(response, "Spinach")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_rejects_prep_hallucinations_for_game_night(self):
        from unittest.mock import patch

        text = "hosting a board game night, help me prep for it"
        junk = {
            "tasks": [
                {"title": "Walk the dog", "task_type": "CHORE", "priority": "MEDIUM",
                 "description": "Take the dog for a walk."},
                {"title": "Mow the lawn", "task_type": "SHOPPING", "priority": "MEDIUM",
                 "description": "Purchase mowing equipment and mow the lawn."},
            ],
            "error": None,
        }
        recovered = {
            "tasks": [
                {"title": "Prep the space for game night", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Tidy the play area before people arrive."},
                {"title": "Set out board games", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Gather the board games for guests."},
            ],
            "error": None,
        }

        def fake_extract(brain_dump, **kwargs):
            if kwargs.get("complete") or kwargs.get("corrective"):
                return recovered
            return junk

        with patch("workflows.services.hf_local.extract_tasks", side_effect=fake_extract):
            with patch("workflows.ai_adapter.plan_from_brain_dump") as planner:
                response = self.client.post(
                    self.url,
                    {"action": "generate", "workspace": self.home.pk, "text": text},
                )
        planner.assert_not_called()
        self.assertContains(response, "game night")
        self.assertContains(response, "board games")
        self.assertNotContains(response, "Walk the dog")
        self.assertNotContains(response, "Mow the lawn")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_rejects_buy_room_hallucinations(self):
        from unittest.mock import patch

        text = (
            "the house is messy and we gotta get the kitchen, bathroom, "
            "and living room cleaned. We also gotta take the trash out"
        )
        junk = {
            "tasks": [
                {"title": "Buy kitchen", "task_type": "SHOPPING", "priority": "MEDIUM",
                 "description": "Purchase kitchen."},
                {"title": "Buy bathroom", "task_type": "SHOPPING", "priority": "MEDIUM",
                 "description": "Purchase bathroom."},
            ],
            "error": None,
        }
        recovered = {
            "tasks": [
                {"title": "Clean the kitchen", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Clean and reset the kitchen."},
                {"title": "Clean the bathroom", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Clean and reset the bathroom."},
                {"title": "Clean the living room", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Tidy and clean the living room."},
                {"title": "Take out the trash", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Empty household trash."},
            ],
            "error": None,
        }

        def fake_extract(brain_dump, **kwargs):
            if kwargs.get("complete") or kwargs.get("corrective"):
                return recovered
            return junk

        with patch("workflows.services.hf_local.extract_tasks", side_effect=fake_extract):
            with patch("workflows.ai_adapter.plan_from_brain_dump") as planner:
                response = self.client.post(
                    self.url,
                    {"action": "generate", "workspace": self.home.pk, "text": text},
                )
        planner.assert_not_called()
        self.assertContains(response, "Clean the kitchen")
        self.assertContains(response, "Clean the bathroom")
        self.assertContains(response, "Take out the trash")
        self.assertNotContains(response, "Buy kitchen")
        self.assertNotContains(response, "Buy bathroom")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_keeps_grounded_tasks_and_drops_inventions(self):
        from unittest.mock import patch

        text = "I need to take the trash out"
        extract = {
            "tasks": [
                {"title": "Take out the trash", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Empty the trash bins."},
                {"title": "Walk the dog", "task_type": "CHORE", "priority": "MEDIUM",
                 "description": "Take the dog for a walk."},
            ],
            "error": None,
        }
        with patch("workflows.services.hf_local.extract_tasks", return_value=extract) as mocked:
            response = self.client.post(
                self.url,
                {"action": "generate", "workspace": self.home.pk, "text": text},
            )
        mocked.assert_called_once()
        self.assertContains(response, "Take out the trash")
        self.assertNotContains(response, "Walk the dog")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_handles_open_phrasing_without_planner(self):
        from unittest.mock import patch

        text = "Can you remind us to email the landlord about renewing the lease next week?"
        extract = {
            "tasks": [
                {"title": "Email the landlord", "task_type": "ERRAND", "priority": "MEDIUM",
                 "description": "Ask about renewing the lease next week."},
            ],
            "error": None,
        }
        with patch("workflows.services.hf_local.extract_tasks", return_value=extract) as mocked:
            response = self.client.post(
                self.url,
                {"action": "generate", "workspace": self.home.pk, "text": text},
            )
        mocked.assert_called_once()
        self.assertContains(response, "Email the landlord")
        self.assertContains(response, "lease")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_retries_when_compound_dump_under_extracted(self):
        from unittest.mock import patch

        text = (
            "we're out of coffee filters and the dishwasher smells weird. "
            "also can someone pay the water bill before Friday"
        )
        first = {
            "tasks": [
                {"title": "Buy coffee filters", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Purchase coffee filters."},
            ],
            "error": None,
        }
        complete = {
            "tasks": [
                {"title": "Buy coffee filters", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Purchase coffee filters."},
                {"title": "Check dishwasher smell", "task_type": "MAINTENANCE", "priority": "MEDIUM",
                 "description": "Inspect the dishwasher that smells weird."},
                {"title": "Pay the water bill", "task_type": "DEADLINE", "priority": "HIGH",
                 "description": "Pay the water bill before Friday."},
            ],
            "error": None,
        }

        def fake_extract(brain_dump, **kwargs):
            if kwargs.get("complete"):
                return complete
            return first

        with patch("workflows.services.hf_local.extract_tasks", side_effect=fake_extract) as mocked:
            response = self.client.post(
                self.url,
                {"action": "generate", "workspace": self.home.pk, "text": text},
            )
        self.assertTrue(any(call.kwargs.get("complete") for call in mocked.call_args_list))
        self.assertContains(response, "Buy coffee filters")
        self.assertContains(response, "dishwasher")
        self.assertContains(response, "water bill")

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_atomizes_shopping_without_second_call(self):
        from unittest.mock import patch

        from workflows.ai_adapter import get_suggestions

        text = "We're out of oat milk, dish soap, and toilet paper."
        extract = {
            "tasks": [
                {"title": "Oat milk, dish soap, and toilet paper are missing",
                 "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Buy the missing household supplies."},
            ],
            "error": None,
        }
        with patch("workflows.services.hf_local.extract_tasks", return_value=extract) as mocked:
            drafts = get_suggestions(text, membership=self.alex_m)
        mocked.assert_called_once()
        titles = [row["title"].lower() for row in drafts]
        self.assertEqual(titles, ["buy oat milk", "buy dish soap", "buy toilet paper"])
        self.assertTrue(mocked.call_args.kwargs.get("members"))

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_drops_negated_shopping(self):
        from unittest.mock import patch

        from workflows.ai_adapter import get_suggestions

        text = "Don't buy milk, we still have some, but the trash is full."
        extract = {
            "tasks": [
                {"title": "Buy milk", "task_type": "SHOPPING", "priority": "MEDIUM",
                 "description": "Purchase milk."},
                {"title": "Take out the trash", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Empty the full trash."},
            ],
            "error": None,
        }
        with patch("workflows.services.hf_local.extract_tasks", return_value=extract):
            drafts = get_suggestions(text, membership=self.alex_m)
        titles = " | ".join(row["title"] for row in drafts).lower()
        self.assertIn("trash", titles)
        self.assertNotIn("milk", titles)

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_recovers_missing_towels(self):
        from unittest.mock import patch

        from workflows.ai_adapter import get_suggestions

        text = (
            "My cousin is crashing Saturday so clear the living room and put out towels. "
            "I still need to venmo Alex for last week's groceries."
        )
        first = {
            "tasks": [
                {"title": "Clear the living room", "task_type": "CHORE", "priority": "HIGH",
                 "description": "Clear the living room before Saturday."},
                {"title": "Venmo Alex for groceries", "task_type": "ERRAND", "priority": "MEDIUM",
                 "description": "Reimburse Alex for last week's groceries."},
            ],
            "error": None,
        }
        complete = {
            "tasks": [
                {"title": "Put out towels", "task_type": "CHORE", "priority": "MEDIUM",
                 "description": "Put out towels for the cousin."},
            ],
            "error": None,
        }

        def fake_extract(brain_dump, **kwargs):
            if kwargs.get("complete"):
                return complete
            return first

        with patch("workflows.services.hf_local.extract_tasks", side_effect=fake_extract) as mocked:
            drafts = get_suggestions(text, membership=self.alex_m)
        self.assertTrue(any(call.kwargs.get("complete") for call in mocked.call_args_list))
        titles = " | ".join(row["title"] for row in drafts).lower()
        self.assertIn("living room", titles)
        self.assertIn("towels", titles)
        self.assertIn("venmo", titles)

    @override_settings(HESTIA_BRAIN_DUMP_BACKEND="local")
    def test_local_mode_splits_dedupes_and_scopes_assignees(self):
        from unittest.mock import patch

        from workflows.ai_adapter import (
            _alias_index,
            _assignee_from_mention,
            get_suggestions,
        )
        from workflows.task_workflow import workspace_assignees

        text = (
            "ugh brain dump before I forget — blake should take the overflowing kitchen "
            "trash out tonight, the bathroom sink is clogged and we probably need a plunger, "
            "and somebody has to be home wednesday 1-3 for the sofa delivery. we're also "
            "completely out of oat milk, dish soap, and toilet paper. rent is due friday and "
            "I still need to venmo alex for last week's groceries. oh and my cousin is "
            "crashing on the couch saturday so we should clear the living room and put out towels."
        )
        first = {
            "tasks": [
                {"title": "Blake takes the kitchen trash out", "task_type": "CHORE",
                 "priority": "HIGH", "description": "Empty the overflowing kitchen trash tonight."},
                {"title": "Bathroom sink needs a plunger", "task_type": "CHORE",
                 "priority": "MEDIUM", "description": "The bathroom sink is clogged."},
                {"title": "Clear living room for the couch", "task_type": "CHORE",
                 "priority": "HIGH", "description": "Clear space for the sofa and the cousin."},
                {"title": "Venmo Alex for groceries", "task_type": "DEADLINE",
                 "priority": "LOW", "description": "Make payment by Friday."},
                {"title": "Oat milk, dish soap, and toilet paper are missing",
                 "task_type": "SHOPPING", "priority": "URGENT",
                 "description": "Buy the missing household supplies."},
            ],
            "error": None,
        }
        complete = {
            "tasks": [
                {"title": "Buy oat milk", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Purchase oat milk."},
                {"title": "Buy dish soap", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Purchase dish soap."},
                {"title": "Buy toilet paper", "task_type": "SHOPPING", "priority": "HIGH",
                 "description": "Purchase toilet paper."},
                {"title": "Pay rent", "task_type": "DEADLINE", "priority": "HIGH",
                 "description": "Rent is due Friday."},
                {"title": "Plunge the bathroom sink", "task_type": "MAINTENANCE",
                 "priority": "MEDIUM", "description": "Unclog the bathroom sink."},
                {"title": "Take kitchen trash out", "task_type": "CHORE",
                 "priority": "HIGH", "description": "Take the kitchen trash out tonight."},
                {"title": "Clear the living room", "task_type": "CHORE",
                 "priority": "HIGH", "description": "Clear the living room before Saturday."},
                {"title": "Put out towels", "task_type": "CHORE", "priority": "MEDIUM",
                 "description": "Put out towels for the cousin."},
                {"title": "Be home for sofa delivery", "task_type": "APPOINTMENT",
                 "priority": "HIGH", "description": "Be home Wednesday 1-3 for the sofa delivery."},
            ],
            "error": None,
        }

        def fake_extract(brain_dump, **kwargs):
            if kwargs.get("complete"):
                return complete
            return first

        with patch("workflows.services.hf_local.extract_tasks", side_effect=fake_extract):
            with patch("workflows.ai_adapter.plan_from_brain_dump") as planner:
                drafts = get_suggestions(text, membership=self.alex_m)
        planner.assert_not_called()
        titles = [row["title"] for row in drafts]
        joined = " | ".join(titles).lower()

        self.assertEqual(sum("trash" in title.lower() for title in titles), 1)
        self.assertEqual(sum("sink" in title.lower() for title in titles), 1)
        self.assertEqual(sum("living room" in title.lower() for title in titles), 1)
        self.assertNotIn("oat milk, dish soap, and toilet paper", joined)
        self.assertIn("buy oat milk", joined)
        self.assertIn("buy dish soap", joined)
        self.assertIn("buy toilet paper", joined)
        self.assertIn("pay rent", joined)
        self.assertIn("put out towels", joined)
        self.assertIn("sofa", joined)
        self.assertIn("venmo alex", joined)

        sink = next(row for row in drafts if "sink" in row["title"].lower())
        self.assertEqual(sink["task_type"], "MAINTENANCE")
        sofa = next(row for row in drafts if "sofa" in row["title"].lower())
        self.assertEqual(sofa["task_type"], "APPOINTMENT")

        trash = next(row for row in drafts if "trash" in row["title"].lower())
        venmo = next(row for row in drafts if "venmo" in row["title"].lower())
        oat = next(row for row in drafts if "oat milk" in row["title"].lower())
        alias_index = _alias_index(list(workspace_assignees(self.home)))
        self.assertEqual(_assignee_from_mention(trash, text, alias_index), self.blake_m)
        self.assertIsNone(_assignee_from_mention(venmo, text, alias_index))
        self.assertIsNone(_assignee_from_mention(oat, text, alias_index))
        self.assertEqual(trash["assignee"], self.blake_m.pk)
        blake_assigned = sum(row["assignee"] == self.blake_m.pk for row in drafts)
        self.assertLess(blake_assigned, len(drafts))
