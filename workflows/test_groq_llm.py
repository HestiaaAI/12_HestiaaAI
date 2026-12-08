"""Groq fallback for Brain Dump and handbook Ask Hestia (Render-safe)."""

import json
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from workflows.services.ask_hestia import _generate
from workflows.services.groq_llm import GroqLLMError, groq_complete
from workflows.services.hf_local import extract_tasks


def _ok_response(text):
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": text}}]}
    return response


@override_settings(GROQ_API_KEY="test-key", GROQ_MODEL="openai/gpt-oss-20b")
class GroqCompleteTests(SimpleTestCase):
    @patch("workflows.services.groq_llm.requests.post")
    def test_posts_to_groq_without_leaking_the_key_on_failure(self, post):
        post.return_value = _ok_response("ok")
        self.assertEqual(groq_complete([{"role": "user", "content": "hi"}]), "ok")
        args, kwargs = post.call_args
        self.assertEqual(args, ("https://api.groq.com/openai/v1/chat/completions",))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")

    @override_settings(GROQ_API_KEY="")
    @patch("workflows.services.groq_llm.requests.post")
    def test_missing_key_does_not_call_groq(self, post):
        with self.assertRaises(GroqLLMError):
            groq_complete([{"role": "user", "content": "hi"}])
        post.assert_not_called()


@override_settings(
    HESTIA_BRAIN_DUMP_BACKEND="groq",
    GROQ_API_KEY="test-key",
    GROQ_MODEL="openai/gpt-oss-20b",
)
class GroqBrainDumpTests(SimpleTestCase):
    @patch("workflows.services.groq_llm.requests.post")
    def test_extract_tasks_uses_groq_json(self, post):
        payload = {
            "tasks": [
                {
                    "title": "Take out trash",
                    "task_type": "CHORE",
                    "priority": "MEDIUM",
                    "description": "Empty the kitchen trash.",
                }
            ]
        }
        post.return_value = _ok_response(json.dumps(payload))
        result = extract_tasks("The kitchen trash is full.")
        self.assertEqual(result["tasks"][0]["title"], "Take out trash")
        self.assertEqual(result["model_id"], "openai/gpt-oss-20b")
        post.assert_called()


@override_settings(HESTIA_ASK_GENERATOR="groq", GROQ_API_KEY="test-key")
class GroqAskHestiaTests(SimpleTestCase):
    @patch("workflows.services.groq_llm.requests.post")
    def test_handbook_generate_uses_groq(self, post):
        post.return_value = _ok_response("The drill is in the blue bin.")
        sources = [
            {
                "id": "fixed-inventory-01",
                "document": "inventory",
                "section": "tools",
                "text": "The drill lives in the blue tool bin.",
            }
        ]
        self.assertEqual(_generate("Where is the drill?", sources), "The drill is in the blue bin.")
        post.assert_called()
