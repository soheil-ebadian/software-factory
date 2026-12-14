"""Unit tests for live LLM adapters (offline via mocked HTTP) & provider factory."""

import io
import json
import unittest
from unittest.mock import patch

from sla_analyzer.llm_client import (
    GeminiLLMClient,
    LiteLLMClient,
    MockLLMClient,
    OpenAILLMClient,
    create_llm_client,
)


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class TestLiveAdapters(unittest.TestCase):
    def test_factory_returns_mock_by_default(self) -> None:
        client = create_llm_client("mock")
        self.assertIsInstance(client, MockLLMClient)

    def test_factory_rejects_unknown_provider(self) -> None:
        with self.assertRaises(ValueError):
            create_llm_client("unknown-provider")

    def test_missing_api_keys_fail_fast(self) -> None:
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(ValueError):
                GeminiLLMClient()
            with self.assertRaises(ValueError):
                OpenAILLMClient()

    def test_gemini_adapter_parses_structured_json(self) -> None:
        expected = {"root_cause_summary": "AZ partition", "milestones": []}
        fake_api_resp = {
            "candidates": [
                {"content": {"parts": [{"text": json.dumps(expected)}]}}
            ]
        }
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_api_resp)) as mock_open:
            client = GeminiLLMClient(api_key="test-key", model="gemini-2.5-flash")
            parsed = client.extract_incident_json("sys", "user")

        self.assertEqual(parsed, expected)
        req = mock_open.call_args[0][0]
        sent = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent["generationConfig"]["temperature"], 0.0)
        self.assertEqual(sent["generationConfig"]["responseMimeType"], "application/json")

    def test_openai_adapter_parses_structured_json(self) -> None:
        expected = {"root_cause_summary": "AZ partition", "milestones": []}
        fake_api_resp = {
            "choices": [
                {"message": {"content": json.dumps(expected)}}
            ]
        }
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_api_resp)) as mock_open:
            client = OpenAILLMClient(api_key="test-key", model="gpt-4o-mini")
            parsed = client.extract_incident_json("sys", "user")

        self.assertEqual(parsed, expected)
        req = mock_open.call_args[0][0]
        sent = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent["temperature"], 0.0)
        self.assertEqual(sent["response_format"], {"type": "json_object"})

    def test_litellm_adapter_routes_alias_and_governance_headers(self) -> None:
        expected = {"root_cause_summary": "AZ partition", "milestones": []}
        fake_api_resp = {
            "choices": [{"message": {"content": json.dumps(expected)}}]
        }
        env = {
            "LITELLM_BASE_URL": "http://litellm.platform.svc:4000/v1",
            "LITELLM_API_KEY": "vk-sla-budget-5usd",
            "LLM_MODEL_ALIAS": "sla-deep-reason",
        }
        with patch.dict("os.environ", env, clear=True):
            client = create_llm_client("litellm")
            self.assertIsInstance(client, LiteLLMClient)
            with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(fake_api_resp)) as mock_open:
                parsed = client.extract_incident_json("sys", "user")

        self.assertEqual(parsed, expected)
        req = mock_open.call_args[0][0]
        self.assertEqual(req.full_url, "http://litellm.platform.svc:4000/v1/chat/completions")
        self.assertEqual(req.get_header("X-litellm-project"), "sla-analyzer")
        self.assertEqual(req.get_header("X-litellm-stage"), "incident-extraction")
        sent = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent["model"], "sla-deep-reason")


if __name__ == "__main__":
    unittest.main()
