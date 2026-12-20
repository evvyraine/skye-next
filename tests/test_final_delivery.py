"""Replay streamed chat turns: no extra request, lost retry, premature stop or phantom web tool."""

import json
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from agents import OpenAIChatCompletionsModel, Runner, function_tool
from openai import AsyncOpenAI

from skye.config import Settings
from skye.exa import ExaService
from skye.memory import MemoryService
from skye.models import ChatSettings, RequestContext
from skye.runtime import AgentRuntime, TurnDelivery


@pytest.mark.parametrize("case", ["simple", "ack", "failed", "parallel", "web", "offline"])
async def test_streamed_final_delivery(case: str, tmp_path: Path) -> None:
    transcript = []
    delivered = []

    async def post(text: str, reply_to: int | None) -> None:
        if text == "failed":
            raise RuntimeError("Delivery rejected")
        delivered.append(text)

    @function_tool
    async def python(code: str) -> str:
        """Execute code."""
        return "ok"

    def provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        transcript.append(body)
        first = len(transcript) == 1
        names = {t["function"]["name"] for t in body["tools"]}
        calls = [("send_message", {"text": "Done", "reply_to": None, "final": True})]
        if first and case in {"web", "offline", "parallel"}:
            assert "web_search" not in names and "python" not in names
            search = ("tool_search", {"query": "search the web for news", "page": 1})
            calls = (
                [search]
                if case != "parallel"
                else [
                    ("send_message", {"text": "Working", "reply_to": None, "final": True}),
                    search,
                ]
            )
        elif first and case in {"ack", "failed"}:
            calls = [("send_message", {"text": case, "reply_to": None, "final": case == "failed"})]
        elif not first and case in {"web", "offline", "parallel"}:
            assert "recall" not in names
            assert ("web_search" in names) == (case == "web")
            assert ("python" in names) == (case != "web")
        assert len(transcript) <= (1 if case == "simple" else 2)
        delta = {
            "role": "assistant",
            "tool_calls": [
                {
                    "type": "function",
                    "index": i,
                    "id": f"call_{len(transcript)}_{i}",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for i, (name, args) in enumerate(calls)
            ],
        }
        chunks = [
            {
                "id": "test",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o",
                "choices": [{"index": 0, "delta": part, "finish_reason": reason}],
            }
            for part, reason in [(delta, None), ({}, "tool_calls")]
        ]
        data = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
        return httpx.Response(
            200, text=data + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"}
        )

    config = Settings(
        telegram_bot_token="123:test", openai_api_key="test", skye_owner_ids="1", _env_file=None
    )
    runtime = AgentRuntime(
        config,
        Mock(),
        MemoryService(Mock()),
        "Skye",
        exa=ExaService("test") if case == "web" else None,
    )
    sandbox = Mock()
    sandbox.tools.return_value = [python]
    agent = runtime._agent(
        RequestContext(7, "private", 7),
        ChatSettings("gpt-4o", "medium"),
        delivery=TurnDelivery(on_reply=post),
        turn_sandbox=sandbox,
        manage_resources=True,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        client = AsyncOpenAI(api_key="test", http_client=http, max_retries=0)
        agent.model = OpenAIChatCompletionsModel("gpt-4o", client)
        result = Runner.run_streamed(agent, "Hello", max_turns=3)
        async for _ in result.stream_events():
            pass
    assert delivered == {"ack": ["ack", "Done"], "parallel": ["Working", "Done"]}.get(
        case, ["Done"]
    )
    assert len(result.raw_responses) == (1 if case == "simple" else 2)
    (tmp_path / "turn.json").write_text(json.dumps(transcript, indent=2))
