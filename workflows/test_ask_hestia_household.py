"""Ask Hestia household facts across Stages 1–3."""

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from expenses.models import RecurringBill
from expenses.purchases import create_item
from expenses.services import request_payment, save_expense
from households.models import Membership, Workspace
from inventory.models import GroceryBatch
from workflows.models import Task
from workflows.services.ask_hestia_household import (
    INTENT_AMBIGUOUS,
    INTENT_BALANCES,
    INTENT_CHORES,
    INTENT_EVENTS,
    INTENT_GROCERIES,
    INTENT_HANDBOOK,
    INTENT_PLAN,
    INTENT_RULES,
    INTENT_SHOPPING,
    INTENT_STOCK,
    STATUS_ACCESS_DENIED,
    STATUS_AMBIGUOUS,
    STATUS_EMPTY_DATA,
    STATUS_NO_HOUSEHOLD,
    STATUS_OK,
    answer_from_household,
    classify_intent,
)
from workflows.services.ask_hestia_intent import cue_scores, stock_item_name
from workflows.task_workflow import create_task_with_schedule


class AskHestiaIntentTests(TestCase):
    def test_classify_intent(self):
        self.assertEqual(classify_intent("What chores are due today?"), INTENT_CHORES)
        self.assertEqual(classify_intent("Which groceries expire soon?"), INTENT_GROCERIES)
        self.assertEqual(classify_intent("Do we have apples?"), INTENT_STOCK)
        self.assertEqual(classify_intent("What do I owe?"), INTENT_BALANCES)
        self.assertEqual(classify_intent("What bills are due this week?"), INTENT_EVENTS)
        self.assertEqual(classify_intent("What’s on the shopping list?"), INTENT_SHOPPING)
        self.assertEqual(classify_intent("Where is the drill?"), INTENT_HANDBOOK)
        self.assertIsNone(answer_from_household(None, "What are the house rules?"))
        self.assertEqual(classify_intent("What chores and balances do I have?"), INTENT_AMBIGUOUS)
        self.assertEqual(classify_intent("Don't we have milk?"), INTENT_STOCK)
        self.assertEqual(classify_intent("Do we not have apples?"), INTENT_STOCK)
        self.assertEqual(classify_intent("Is it my week for the kitchen?"), INTENT_CHORES)
        self.assertEqual(classify_intent("Did anyone take out the recycling yet?"), INTENT_CHORES)

    def test_paraphrases_use_meaning_not_templates(self):
        self.assertEqual(classify_intent("Anything I need to clean today?"), INTENT_CHORES)
        self.assertEqual(classify_intent("Any apples around?"), INTENT_STOCK)
        self.assertEqual(classify_intent("Got milk?"), INTENT_STOCK)
        self.assertEqual(classify_intent("Who do I need to pay?"), INTENT_BALANCES)
        self.assertEqual(classify_intent("What's happening this week?"), INTENT_EVENTS)
        self.assertEqual(classify_intent("What should we pick up?"), INTENT_SHOPPING)
        self.assertEqual(classify_intent("What's about to go off?"), INTENT_GROCERIES)
        self.assertEqual(classify_intent("Where does the drill live?"), INTENT_HANDBOOK)

    @patch("workflows.services.ask_hestia_intent.embedding_scores")
    def test_embeddings_can_route_unstructured_wording(self, embed):
        embed.return_value = {
            INTENT_STOCK: 0.82,
            INTENT_HANDBOOK: 0.21,
            INTENT_CHORES: 0.18,
            INTENT_GROCERIES: 0.19,
            INTENT_BALANCES: 0.12,
            INTENT_EVENTS: 0.11,
            INTENT_SHOPPING: 0.16,
            INTENT_PLAN: 0.14,
            INTENT_RULES: 0.10,
        }
        with self.settings(HESTIA_ASK_INTENT_EMBEDDINGS_IN_TESTS=True):
            self.assertEqual(
                classify_intent("mind grabbing some fruit from the produce drawer?"),
                INTENT_STOCK,
            )

    def test_money_wording_is_not_treated_as_stock(self):
        self.assertEqual(cue_scores("Any money leaving the account soon?")[INTENT_STOCK], 0)
        self.assertGreaterEqual(cue_scores("Any apples around?")[INTENT_STOCK], 3)

    @patch("workflows.services.ask_hestia_intent.embedding_scores")
    def test_empty_cues_keep_embedding_score(self, embed):
        embed.return_value = {
            INTENT_CHORES: 0.42,
            INTENT_GROCERIES: 0.36,
            INTENT_STOCK: 0.33,
            INTENT_PLAN: 0.33,
            INTENT_SHOPPING: 0.30,
            INTENT_BALANCES: 0.18,
            INTENT_EVENTS: 0.16,
            INTENT_HANDBOOK: 0.14,
            INTENT_RULES: 0.10,
        }
        with self.settings(HESTIA_ASK_INTENT_EMBEDDINGS_IN_TESTS=True):
            self.assertEqual(classify_intent("What's still on me before bed?"), INTENT_CHORES)

    def test_stock_item_name_keeps_the_food_not_the_filler(self):
        self.assertEqual(stock_item_name("Did we already go through the bread?"), "bread")
        self.assertEqual(stock_item_name("Can I eat the last of the yogurt?"), "yogurt")
        self.assertEqual(stock_item_name("Do we have skim milk?"), "skim milk")
        self.assertEqual(
            stock_item_name("Did we already go through the milk?", known_names=["Milk"]),
            "Milk",
        )
        self.assertEqual(stock_item_name("Is the milk over?"), "milk")
        self.assertEqual(stock_item_name("Is the spinach still good?"), "spinach")


class AskHestiaHouseholdFactTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.alex = User.objects.create_user(username="ask-alex")
        cls.blake = User.objects.create_user(username="ask-blake")
        cls.outsider = User.objects.create_user(username="ask-outsider")
        cls.home = Workspace.objects.create(name="Ask Home", timezone="UTC")
        cls.other = Workspace.objects.create(name="Ask Other", timezone="UTC")
        cls.alex_home = Membership.objects.create(
            user=cls.alex, workspace=cls.home, display_name="Alex", role="OWNER"
        )
        cls.blake_home = Membership.objects.create(
            user=cls.blake, workspace=cls.home, display_name="Blake"
        )
        cls.outsider_other = Membership.objects.create(
            user=cls.outsider, workspace=cls.other, display_name="Outsider", role="OWNER"
        )
        today = timezone.now().replace(hour=12, minute=0, second=0, microsecond=0)
        cls.today = today.date()
        create_task_with_schedule(
            task=Task(workspace=cls.home, title="Wipe counters", task_type=Task.TaskType.CHORE),
            due_at=today,
            assignee=cls.alex_home,
            proposed_by=cls.alex_home,
        )
        create_task_with_schedule(
            task=Task(workspace=cls.home, title="Sweep porch", task_type=Task.TaskType.CHORE),
            due_at=today,
            assignee=cls.blake_home,
            proposed_by=cls.alex_home,
        )
        create_task_with_schedule(
            task=Task(workspace=cls.home, title="Shared recycling", task_type=Task.TaskType.CHORE),
            due_at=today,
        )
        create_task_with_schedule(
            task=Task(workspace=cls.other, title="Secret laundry", task_type=Task.TaskType.CHORE),
            due_at=today,
            assignee=cls.outsider_other,
            proposed_by=cls.outsider_other,
        )
        GroceryBatch.objects.create(
            workspace=cls.home,
            name="Milk",
            quantity=Decimal("1"),
            unit="carton",
            storage=GroceryBatch.Storage.FRIDGE,
            expires_on=cls.today + timedelta(days=1),
        )
        GroceryBatch.objects.create(
            workspace=cls.home,
            name="Rice",
            quantity=Decimal("2"),
            unit="kg",
            storage=GroceryBatch.Storage.PANTRY,
            expires_on=cls.today + timedelta(days=30),
        )
        GroceryBatch.objects.create(
            workspace=cls.other,
            name="Hidden yogurt",
            quantity=Decimal("1"),
            unit="tub",
            storage=GroceryBatch.Storage.FRIDGE,
            expires_on=cls.today + timedelta(days=1),
        )

    def test_chores_are_viewer_private_with_shared_unassigned(self):
        alex = answer_from_household(self.alex_home, "What chores are due today?")
        blake = answer_from_household(self.blake_home, "What tasks are due today?")
        outsider = answer_from_household(self.outsider_other, "What chores are due today?")
        self.assertEqual(alex["intent"], INTENT_CHORES)
        self.assertEqual(alex["status"], STATUS_OK)
        self.assertIn("Wipe counters", alex["answer"])
        self.assertIn("Shared recycling", alex["answer"])
        self.assertNotIn("Sweep porch", alex["answer"])
        self.assertIn("Sweep porch", blake["answer"])
        self.assertIn("Shared recycling", blake["answer"])
        self.assertNotIn("Wipe counters", blake["answer"])
        self.assertNotIn("Secret laundry", alex["answer"])
        self.assertIn("Secret laundry", outsider["answer"])
        self.assertNotIn("Wipe counters", outsider["answer"])

    def test_groceries_answer_is_shared_and_isolated(self):
        alex = answer_from_household(self.alex_home, "Which groceries expire soon?")
        blake = answer_from_household(self.blake_home, "What food is going bad?")
        outsider = answer_from_household(self.outsider_other, "What groceries expire soon?")
        self.assertEqual(alex["intent"], INTENT_GROCERIES)
        self.assertIn("Milk", alex["answer"])
        self.assertNotIn("Rice", alex["answer"])
        self.assertNotIn("Hidden yogurt", alex["answer"])
        self.assertEqual(blake["answer"], alex["answer"])
        self.assertIn("Hidden yogurt", outsider["answer"])
        self.assertNotIn("Milk", outsider["answer"])

    def test_named_stock_is_shared_and_isolated(self):
        alex = answer_from_household(self.alex_home, "Do we have milk?")
        blake = answer_from_household(self.blake_home, "Do we still have milk?")
        outsider = answer_from_household(self.outsider_other, "Do we have yogurt?")
        missing = answer_from_household(self.alex_home, "Do we have apples?")
        around = answer_from_household(self.alex_home, "Any apples around?")
        got = answer_from_household(self.blake_home, "Got milk?")
        self.assertEqual(alex["intent"], INTENT_STOCK)
        self.assertEqual(alex["status"], STATUS_OK)
        self.assertIn("Milk", alex["answer"])
        self.assertNotIn("Rice", alex["answer"])
        self.assertNotIn("Hidden yogurt", alex["answer"])
        self.assertEqual(blake["answer"], alex["answer"])
        self.assertIn("Hidden yogurt", outsider["answer"])
        self.assertNotIn("Milk", outsider["answer"])
        self.assertEqual(missing["status"], STATUS_EMPTY_DATA)
        self.assertIn("apples", missing["answer"].lower())
        self.assertNotIn("Milk", missing["answer"])
        self.assertEqual(around["status"], STATUS_EMPTY_DATA)
        self.assertIn("apples", around["answer"].lower())
        self.assertEqual(got["intent"], INTENT_STOCK)
        self.assertIn("Milk", got["answer"])
        tag = answer_from_household(self.alex_home, "Don't we have milk?")
        self.assertEqual(tag["intent"], INTENT_STOCK)
        self.assertIn("Milk", tag["answer"])
        missing_neg = answer_from_household(self.alex_home, "Do we not have apples?")
        self.assertEqual(missing_neg["intent"], INTENT_STOCK)
        self.assertEqual(missing_neg["status"], STATUS_EMPTY_DATA)

    @patch("workflows.services.ask_hestia_household.intents_to_answer")
    def test_slang_stock_lookup_uses_the_food_name(self, intents):
        intents.return_value = [("Did we already go through the bread?", INTENT_STOCK)]
        bread = answer_from_household(self.alex_home, "Did we already go through the bread?")
        self.assertEqual(bread["intent"], INTENT_STOCK)
        self.assertIn("bread", bread["answer"].lower())
        self.assertNotIn("already through", bread["answer"].lower())
        intents.return_value = [("Did we already go through the milk?", INTENT_STOCK)]
        milk = answer_from_household(self.alex_home, "Did we already go through the milk?")
        self.assertIn("Milk", milk["answer"])

    def test_empty_data_status(self):
        empty_day = Workspace.objects.create(name="Empty Day", timezone="UTC")
        member = Membership.objects.create(
            user=get_user_model().objects.create_user(username="ask-empty"),
            workspace=empty_day,
            display_name="Empty",
            role="OWNER",
        )
        result = answer_from_household(member, "What chores are due today?")
        self.assertEqual(result["status"], STATUS_EMPTY_DATA)

    def test_handbook_intent_returns_none(self):
        self.assertIsNone(answer_from_household(self.alex_home, "Where is the drill?"))

    def test_no_membership_prompts_household_selection(self):
        result = answer_from_household(None, "What chores are due today?")
        self.assertEqual(result["status"], STATUS_NO_HOUSEHOLD)
        self.assertIn("Select a household", result["answer"])

    def test_two_topics_are_answered_together(self):
        both = answer_from_household(self.alex_home, "Tell me my chores and balances")
        self.assertEqual(both["status"], STATUS_OK)
        self.assertIn("Wipe counters", both["answer"])
        self.assertIn("settled", both["answer"].lower())
        compound = answer_from_household(
            self.alex_home,
            "Do we have milk, and what chores are due today?",
        )
        self.assertIn("Milk", compound["answer"])
        self.assertIn("Wipe counters", compound["answer"])
        self.assertIn("+", compound["intent"])
        named = answer_from_household(self.alex_home, "What chores and balances do I have?")
        self.assertEqual(named["status"], STATUS_OK)
        self.assertIn("Wipe counters", named["answer"])
        self.assertIn("settled", named["answer"].lower())
        three = answer_from_household(
            self.alex_home,
            "What chores, balances, and shopping do I have?",
        )
        self.assertEqual(three["status"], STATUS_AMBIGUOUS)
        self.assertEqual(three["intent"], INTENT_AMBIGUOUS)

    def test_revoked_membership_is_access_denied(self):
        self.blake_home.is_active = False
        self.blake_home.save(update_fields=["is_active"])
        result = answer_from_household(self.blake_home, "What do I owe?")
        self.assertEqual(result["status"], STATUS_ACCESS_DENIED)


class AskHestiaBalanceFactTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.alex = User.objects.create_user(username="ask-bal-alex")
        cls.blake = User.objects.create_user(username="ask-bal-blake")
        cls.casey = User.objects.create_user(username="ask-bal-casey")
        cls.outsider = User.objects.create_user(username="ask-bal-outsider")
        cls.home = Workspace.objects.create(name="Balance Home", timezone="UTC")
        cls.other = Workspace.objects.create(name="Balance Other", timezone="UTC")
        cls.alex_m = Membership.objects.create(
            user=cls.alex, workspace=cls.home, display_name="Alex", role="OWNER"
        )
        cls.blake_m = Membership.objects.create(
            user=cls.blake, workspace=cls.home, display_name="Blake"
        )
        cls.casey_m = Membership.objects.create(
            user=cls.casey, workspace=cls.home, display_name="Casey"
        )
        cls.outsider_m = Membership.objects.create(
            user=cls.outsider, workspace=cls.other, display_name="Outsider", role="OWNER"
        )
        save_expense(
            cls.alex_m,
            {
                "title": "Shared dinner",
                "amount": Decimal("30.00"),
                "paid_by": cls.alex_m,
                "date": timezone.localdate(),
                "category": "groceries",
                "split_method": "equal",
                "note": "",
            },
            {cls.alex_m.pk: 1500, cls.blake_m.pk: 1500},
            uuid4(),
        )
        other_payer = Membership.objects.create(
            user=User.objects.create_user(username="ask-bal-other-payer"),
            workspace=cls.other,
            display_name="OtherPayer",
        )
        save_expense(
            other_payer,
            {
                "title": "Secret trip",
                "amount": Decimal("80.00"),
                "paid_by": other_payer,
                "date": timezone.localdate(),
                "category": "other",
                "split_method": "equal",
                "note": "",
            },
            {other_payer.pk: 4000, cls.outsider_m.pk: 4000},
            uuid4(),
        )
        request_payment(cls.blake_m, cls.alex_m, 500, "Partial cash", uuid4())

    def test_roommates_see_different_viewer_scoped_debts(self):
        alex = answer_from_household(self.alex_m, "What do I owe?")
        blake = answer_from_household(self.blake_m, "What do I owe?")
        casey = answer_from_household(self.casey_m, "What do I owe?")
        self.assertEqual(alex["intent"], INTENT_BALANCES)
        self.assertIn("Blake owes you $15.00", alex["answer"])
        self.assertNotIn("You owe", alex["answer"])
        self.assertIn("You owe Alex $15.00", blake["answer"])
        self.assertIn("Pending: Blake → Alex $5.00", blake["answer"])
        self.assertIn("Pending: Blake → Alex $5.00", alex["answer"])
        self.assertNotIn("Outsider", alex["answer"])
        self.assertNotIn("$40.00", alex["answer"])
        self.assertEqual(casey["status"], STATUS_EMPTY_DATA)
        self.assertIn("settled up", casey["answer"].lower())
        self.assertNotIn("Blake", casey["answer"])

    def test_other_household_balance_is_isolated(self):
        outsider = answer_from_household(self.outsider_m, "Who owes whom?")
        self.assertIn("You owe OtherPayer $40.00", outsider["answer"])
        self.assertNotIn("Alex", outsider["answer"])
        self.assertNotIn("Blake", outsider["answer"])


class AskHestiaEventsAndShoppingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.alex = User.objects.create_user(username="ask-ev-alex")
        cls.blake = User.objects.create_user(username="ask-ev-blake")
        cls.home = Workspace.objects.create(name="Event Home", timezone="UTC")
        cls.alex_m = Membership.objects.create(
            user=cls.alex, workspace=cls.home, display_name="Alex", role="OWNER"
        )
        cls.blake_m = Membership.objects.create(
            user=cls.blake, workspace=cls.home, display_name="Blake"
        )
        today = timezone.localdate()
        shared = RecurringBill.objects.create(
            workspace=cls.home,
            title="Internet",
            amount_cents=6000,
            paid_by=cls.alex_m,
            created_by=cls.alex_m,
            next_due=today + timedelta(days=2),
            active=True,
        )
        shared.participants.add(cls.alex_m, cls.blake_m)
        private_bill = RecurringBill.objects.create(
            workspace=cls.home,
            title="Blake phone",
            amount_cents=4000,
            paid_by=cls.blake_m,
            created_by=cls.blake_m,
            next_due=today + timedelta(days=3),
            active=True,
        )
        private_bill.participants.add(cls.blake_m)
        create_item(cls.alex_m, "Milk", 1, "household")
        create_item(cls.alex_m, "Birthday candles", 1, "personal")

    def test_events_are_participant_scoped(self):
        alex = answer_from_household(self.alex_m, "What bills are due this week?")
        blake = answer_from_household(self.blake_m, "What events are coming up?")
        self.assertEqual(alex["intent"], INTENT_EVENTS)
        self.assertIn("Internet", alex["answer"])
        self.assertNotIn("Blake phone", alex["answer"])
        self.assertIn("Internet", blake["answer"])
        self.assertIn("Blake phone", blake["answer"])

    def test_personal_shopping_stays_private(self):
        alex = answer_from_household(self.alex_m, "What’s on the shopping list?")
        blake = answer_from_household(self.blake_m, "What’s on the shopping list?")
        self.assertEqual(alex["intent"], INTENT_SHOPPING)
        self.assertIn("Milk", alex["answer"])
        self.assertIn("Birthday candles", alex["answer"])
        self.assertIn("Milk", blake["answer"])
        self.assertNotIn("Birthday candles", blake["answer"])


class AskHestiaHouseholdPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.alex = User.objects.create_user(username="ask-page-alex")
        cls.blake = User.objects.create_user(username="ask-page-blake")
        cls.home = Workspace.objects.create(name="Page Home", timezone="UTC")
        cls.alex_m = Membership.objects.create(
            user=cls.alex, workspace=cls.home, display_name="Alex", role="OWNER"
        )
        cls.blake_m = Membership.objects.create(
            user=cls.blake, workspace=cls.home, display_name="Blake"
        )
        noon = timezone.now().replace(hour=12, minute=0, second=0, microsecond=0)
        create_task_with_schedule(
            task=Task(workspace=cls.home, title="Mop kitchen", task_type=Task.TaskType.CHORE),
            due_at=noon,
            assignee=cls.alex_m,
            proposed_by=cls.alex_m,
        )
        GroceryBatch.objects.create(
            workspace=cls.home,
            name="Spinach",
            quantity=Decimal("1"),
            unit="bag",
            storage=GroceryBatch.Storage.FRIDGE,
            expires_on=noon.date() + timedelta(days=2),
        )
        save_expense(
            cls.alex_m,
            {
                "title": "Paper towels",
                "amount": Decimal("10.00"),
                "paid_by": cls.alex_m,
                "date": timezone.localdate(),
                "category": "home",
                "split_method": "equal",
                "note": "",
            },
            {cls.alex_m.pk: 500, cls.blake_m.pk: 500},
            uuid4(),
        )

    def setUp(self):
        self.url = reverse("ask-hestia")

    def _login(self, user, membership):
        self.client.force_login(user)
        session = self.client.session
        session["active_workspace_id"] = str(membership.workspace_id)
        session.save()

    @patch("workflows.ask_hestia_views.answer_question")
    def test_household_chores_skip_handbook(self, handbook):
        self._login(self.alex, self.alex_m)
        response = self.client.post(self.url, {"question": "What chores are due today?"})
        handbook.assert_not_called()
        self.assertContains(response, "Mop kitchen")
        self.assertContains(response, "Open tasks due today")

    @patch("workflows.ask_hestia_views.answer_question")
    def test_roommate_sees_same_groceries(self, handbook):
        self._login(self.blake, self.blake_m)
        response = self.client.post(self.url, {"question": "Which groceries expire soon?"})
        handbook.assert_not_called()
        self.assertContains(response, "Spinach")
        self.assertContains(response, "Open groceries")

    @patch("workflows.ask_hestia_views.answer_question")
    def test_compound_question_answers_both_topics(self, handbook):
        self._login(self.alex, self.alex_m)
        response = self.client.post(
            self.url,
            {"question": "Do we have spinach, and what chores are due today?"},
        )
        handbook.assert_not_called()
        self.assertContains(response, "Spinach")
        self.assertContains(response, "Mop kitchen")

    @patch("workflows.ask_hestia_views.answer_question")
    def test_tag_stock_question_skips_handbook(self, handbook):
        self._login(self.blake, self.blake_m)
        response = self.client.post(self.url, {"question": "Don't we have spinach?"})
        handbook.assert_not_called()
        self.assertContains(response, "Spinach")

    @patch("workflows.ask_hestia_views.answer_question")
    def test_named_stock_skips_handbook(self, handbook):
        self._login(self.blake, self.blake_m)
        response = self.client.post(self.url, {"question": "Do we have spinach?"})
        handbook.assert_not_called()
        self.assertContains(response, "Spinach")
        self.assertContains(response, "Open groceries")
        self.assertNotContains(response, "household handbook could not find")

    @patch("workflows.ask_hestia_views.answer_question")
    def test_balances_skip_handbook_and_stay_viewer_scoped(self, handbook):
        self._login(self.blake, self.blake_m)
        response = self.client.post(self.url, {"question": "What do I owe?"})
        handbook.assert_not_called()
        self.assertContains(response, "You owe Alex $5.00")
        self.assertContains(response, "Open settle-up")
        self.assertNotContains(response, "Blake owes you")

    @patch("workflows.ask_hestia_views.answer_question")
    @patch("workflows.ask_hestia_views.resolve_active_membership")
    def test_revoked_membership_mid_request(self, resolve, handbook):
        # Simulate access loss after the request resolved membership, before facts load.
        resolve.return_value = self.blake_m
        self.client.force_login(self.blake)
        Membership.objects.filter(pk=self.blake_m.pk).update(is_active=False)
        response = self.client.post(self.url, {"question": "What do I owe?"})
        handbook.assert_not_called()
        self.assertEqual(response.context["result"]["status"], STATUS_ACCESS_DENIED)
        self.assertContains(response, "no longer have access")

    @patch("workflows.ask_hestia_views.answer_question")
    def test_handbook_fallback_still_used(self, handbook):
        handbook.return_value = {
            "status": "ok",
            "answer": "The drill is in the blue bin.",
            "sources": [],
            "latency_seconds": 0.1,
        }
        self._login(self.alex, self.alex_m)
        response = self.client.post(self.url, {"question": "Where is the drill?"})
        handbook.assert_called_once_with("Where is the drill?")
        self.assertContains(response, "The drill is in the blue bin.")

    @patch("workflows.ask_hestia_views.answer_question")
    def test_model_unavailable_status(self, handbook):
        from workflows.services.ask_hestia import AskHestiaError

        handbook.side_effect = AskHestiaError(
            "model_unavailable", "Ask Hestia is temporarily unavailable."
        )
        self._login(self.alex, self.alex_m)
        response = self.client.post(self.url, {"question": "Where is the drill?"})
        self.assertEqual(response.context["result"]["status"], "model_unavailable")
        self.assertContains(response, "temporarily unavailable")
