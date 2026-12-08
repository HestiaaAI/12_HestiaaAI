"""Groq fallback for Brain Dump and handbook Ask Hestia (Render-safe)."""

import json
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings

from workflows.services.ask_hestia import UNKNOWN, answer_question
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
        self.assertEqual(kwargs["json"]["reasoning_effort"], "low")
        self.assertFalse(kwargs["json"]["include_reasoning"])
        self.assertGreater(kwargs["json"]["max_completion_tokens"], 640)

    @patch("workflows.services.groq_llm.requests.post")
    def test_rejection_logs_only_http_status(self, post):
        post.return_value = Mock(status_code=401, text="private response")
        with self.assertLogs("workflows.services.groq_llm", level="WARNING") as logged:
            with self.assertRaises(GroqLLMError):
                groq_complete([{"role": "user", "content": "private prompt"}])
        self.assertEqual(logged.output, [
            "WARNING:workflows.services.groq_llm:Groq completion returned HTTP 401"
        ])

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
    @patch("workflows.services.ask_hestia._index", side_effect=AssertionError("local model loaded"))
    @patch("workflows.services.groq_llm.requests.post")
    def test_handbook_retrieves_real_passages_and_generates_without_local_models(self, post, index):
        post.return_value = _ok_response("The drill is in the blue bin.")
        result = answer_question("Where is the shared cordless drill?")
        self.assertEqual(result["status"], "ok")
        self.assertIsNone(result["embedding_model_id"])
        self.assertEqual(result["answer"], "The drill is in the blue bin.")
        self.assertIn("blue tool bin in the hallway cupboard", result["sources"][0]["text"])
        self.assertIn("blue tool bin", post.call_args.kwargs["json"]["messages"][1]["content"])
        index.assert_not_called()

    @patch("workflows.services.groq_llm.requests.post")
    def test_no_matching_handbook_passage_skips_groq(self, post):
        result = answer_question("Who synthesized krypton?")
        self.assertEqual(result["status"], "no_context")
        self.assertEqual(result["answer"], UNKNOWN)
        post.assert_not_called()
