"""Unit tests for Brain Dump JSON parsing (no model download required)."""

import json

from django.test import SimpleTestCase

from workflows.services.brain_dump import (
    BrainDumpError,
    SYSTEM_INSTRUCTION,
    build_user_prompt,
    clause_is_cancelled,
    concern_units,
    parse_tasks_payload,
    split_shopping_title,
    validate_payload,
    validate_task_draft,
)


class BrainDumpParseTests(SimpleTestCase):
    def test_shared_instruction_mentions_json_shape(self):
        self.assertIn('"tasks"', SYSTEM_INSTRUCTION)
        self.assertIn("SHOPPING", SYSTEM_INSTRUCTION)
        self.assertIn("Skip anything already done", SYSTEM_INSTRUCTION)

    def test_concern_units_split_party_and_shopping(self):
        units = " | ".join(concern_units(
            "There's a party tonight and we're out of food, cups, and trash bags. "
            "The kitchen is messy too."
        )).lower()
        self.assertIn("party", units)
        self.assertIn("buy food", units)
        self.assertIn("buy cups", units)
        self.assertIn("buy trash bags", units)
        self.assertIn("kitchen is messy", units)

    def test_concern_units_split_rooms_and_skip_cancelled(self):
        rooms = concern_units(
            "the house is messy and we gotta get the kitchen, bathroom, "
            "and living room cleaned. We also gotta take the trash out"
        )
        joined = " | ".join(rooms).lower()
        self.assertIn("clean the kitchen", joined)
        self.assertIn("clean the bathroom", joined)
        self.assertIn("clean the living room", joined)
        self.assertIn("trash", joined)
        skipped = concern_units(
            "Don't buy milk, we still have some, but the trash is full."
        )
        skipped_text = " | ".join(skipped).lower()
        self.assertNotIn("milk", skipped_text)
        self.assertIn("trash", skipped_text)
        self.assertTrue(clause_is_cancelled("already took the trash out"))
        self.assertTrue(clause_is_cancelled("don't buy milk"))
        self.assertFalse(clause_is_cancelled("the trash is already overflowing"))

    def test_concern_units_split_guest_chores(self):
        units = concern_units(
            "My cousin is crashing Saturday so clear the living room and put out towels. "
            "I still need to venmo Alex for last week's groceries."
        )
        joined = " | ".join(units).lower()
        self.assertIn("towels", joined)
        self.assertIn("living room", joined)
        self.assertTrue("venmo" in joined or "alex" in joined)
        self.assertGreaterEqual(len(units), 3)

    def test_split_shopping_title(self):
        items = split_shopping_title("Oat milk, dish soap, and toilet paper are missing")
        self.assertEqual(items, ["Oat milk", "dish soap", "toilet paper"])

    def test_build_user_prompt_rejects_empty(self):
        with self.assertRaises(BrainDumpError):
            build_user_prompt("   ")

    def test_few_shot_includes_examples_and_household_message(self):
        prompt = build_user_prompt("Need milk.", shot_mode="few")
        self.assertIn("Example input:", prompt)
        self.assertIn("Household message: Need milk.", prompt)
        self.assertIn("JSON output:", prompt)
        self.assertIn("Buy oat milk", prompt)
        self.assertIn("Pay rent", prompt)
        self.assertIn("Put out towels", prompt)
        self.assertIn("Cover each of these as its own task:", prompt)

    def test_zero_shot_has_no_examples(self):
        prompt = build_user_prompt("Need milk.", shot_mode="zero")
        self.assertNotIn("Example input:", prompt)

    def test_parse_valid_object(self):
        raw = json.dumps({
            "tasks": [{
                "title": "Buy dish soap",
                "task_type": "SHOPPING",
                "priority": "HIGH",
                "description": "Kitchen is out.",
            }]
        })
        tasks, warnings = parse_tasks_payload(raw)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["title"], "Buy dish soap")
        self.assertEqual(tasks[0]["task_type"], "SHOPPING")
        self.assertEqual(warnings, [])

    def test_parse_strips_leading_prose(self):
        payload = {
            "tasks": [{
                "title": "Call plumber",
                "task_type": "MAINTENANCE",
                "priority": "URGENT",
                "description": "Leak under sink.",
            }]
        }
        raw = "Sure.\n" + json.dumps(payload)
        tasks, _ = parse_tasks_payload(raw)
        self.assertEqual(tasks[0]["title"], "Call plumber")

    def test_validate_payload_rejects_empty_description(self):
        errors = validate_payload({
            "tasks": [{
                "title": "X",
                "task_type": "CHORE",
                "priority": "LOW",
                "description": "",
            }]
        })
        self.assertTrue(any("empty description" in e for e in errors))

    def test_unknown_enums_coerced_in_draft(self):
        draft, warnings = validate_task_draft({
            "title": "Something odd",
            "task_type": "not-a-type",
            "priority": "super",
            "description": "ok",
        })
        self.assertEqual(draft["task_type"], "OTHER")
        self.assertEqual(draft["priority"], "MEDIUM")
        self.assertEqual(len(warnings), 2)

    def test_invalid_json_raises(self):
        with self.assertRaises(BrainDumpError):
            parse_tasks_payload("not json at all")
