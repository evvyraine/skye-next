"""Exercise streamed Chat Completions: no early schemas, stale permissions or cross-run leaks."""

import json

import httpx
from agents import Agent, OpenAIChatCompletionsModel, Runner, function_tool
from openai import AsyncOpenAI

from skye.discovery import discoverable


async def test_streamed_discovery(tmp_path) -> None:
    transcript = []

    @function_tool
    async def calendar_find_meeting(day: str) -> str:
        """Find calendar appointments."""
        return "Orchid at noon on " + day

    @function_tool
    async def inbox_search(query: str) -> str:
        """Search email."""
        return query

    @function_tool(is_enabled=False)
    async def calendar_private() -> str:
        return "restricted"

    def provider(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        transcript.append(body)
        step = len(transcript) % 3
        names = {t["function"]["name"] for t in body["tools"]}
        assert names == ({"tool_search"} if step == 1 else {"tool_search", "calendar_find_meeting"})
        assert "restricted" not in request.content.decode()
        delta = {"role": "assistant", "content": "Done"}
        if step:
            name = "tool_search" if step == 1 else "calendar_find_meeting"
            args = {"query": "calendar appointments"} if step == 1 else {"day": "Monday"}
            delta = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "type": "function",
                        "index": 0,
                        "id": f"call_{step}",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            }
        else:
            assert "Orchid at noon on Monday" in request.content.decode()
        chunks = [
            {
                "id": "test",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o",
                "choices": [{"index": 0, "delta": part, "finish_reason": reason}],
            }
            for part, reason in [(delta, None), ({}, "tool_calls" if step else "stop")]
        ]
        data = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
        return httpx.Response(
            200, text=data + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        client = AsyncOpenAI(api_key="test", http_client=http)
        for _ in range(2):
            tools = discoverable([calendar_find_meeting, inbox_search, calendar_private])
            agent = Agent(
                name="Skye", tools=tools, model=OpenAIChatCompletionsModel("gpt-4o", client)
            )
            run = Runner.run_streamed(agent, "Find Monday's appointments")
            async for _event in run.stream_events():
                pass
            assert run.final_output == "Done"
    (tmp_path / "discovery.json").write_text(json.dumps(transcript, indent=2))
