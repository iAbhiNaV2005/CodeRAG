"""Unit tests for SSE streaming text extraction and LLM fallback."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

from src.api.routers.chat import _extract_token_text, _stream_answer
from src.config import is_quota_error


def test_extract_plain_string():
    assert _extract_token_text(SimpleNamespace(content="hello")) == "hello"


def test_extract_list_of_strings():
    assert _extract_token_text(SimpleNamespace(content=["hello ", "world"])) == "hello world"


def test_extract_content_blocks_ignores_thinking():
    chunk = SimpleNamespace(
        content=[
            {"type": "thinking", "thinking": "internal"},
            {"type": "text", "text": "Here is "},
            {"type": "text", "text": "the answer."},
        ]
    )
    assert _extract_token_text(chunk) == "Here is the answer."


def test_extract_empty_list():
    assert _extract_token_text(SimpleNamespace(content=[])) == ""


def test_is_quota_error():
    assert is_quota_error(RuntimeError("429 RESOURCE_EXHAUSTED")) is True
    assert is_quota_error(ValueError("invalid syntax")) is False


def test_stream_falls_back_on_429():
    class FailingLLM:
        async def astream(self, _messages):
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")
            yield  # pragma: no cover

    class WorkingLLM:
        async def astream(self, _messages):
            yield SimpleNamespace(content="Fallback answer")

    fake_result = SimpleNamespace(
        file_path="src/index.ts",
        start_line=1,
        end_line=10,
        language="typescript",
        content="export default function is() {}",
        similarity=0.9,
    )

    async def collect():
        events = []
        async for ev in _stream_answer("How does it work?", "repo_1", None, "u1"):
            events.append(ev)
        return events

    with patch("src.api.routers.chat.get_or_create_session", return_value={"session_id": "s1"}), \
         patch("src.api.routers.chat.embed_query", return_value=[0.1]), \
         patch("src.api.routers.chat.search_similar", return_value=[fake_result]), \
         patch("src.api.routers.chat.get_chat_history", return_value=[]), \
         patch("src.api.routers.chat.append_chat_message"), \
         patch("src.api.routers.chat.get_llm_candidates", return_value=["gemini-3.6-flash", "gemini-3.5-flash-lite"]), \
         patch("src.api.routers.chat.get_llm", side_effect=[FailingLLM(), WorkingLLM()]):
        events = asyncio.run(collect())

    payloads = [ev["data"] for ev in events]
    assert any('"Fallback answer"' in p for p in payloads)
    assert not any('"type": "error"' in p for p in payloads)
