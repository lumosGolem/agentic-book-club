import json

import httpx
import pytest
from google.genai import types

import club_members.member_one.agent as kai
import club_members.member_three.agent as mack
import club_members.member_two.agent as river
from club_members.models import EndpointModel, build_model, to_chat_payload
from google.adk.models.llm_request import LlmRequest


LINEUP = {
    river: ("Qwen/Qwen3-4B-Instruct-2507", "RIVER_MODEL_URL"),
    kai: ("google/gemma-4-E4B-it", "KAI_MODEL_URL"),
    mack: ("mistralai/Mistral-7B-Instruct-v0.3", "MACK_MODEL_URL"),
}


def test_each_persona_has_its_own_model():
    assert len({spec[0] for spec in LINEUP.values()}) == 3
    for module, (model_id, env_name) in LINEUP.items():
        assert module.MODEL_ID == model_id
        assert module.MODEL_URL_ENV == env_name
    assert "gemini" not in " ".join(module.MODEL_ID for module in LINEUP).lower()


def test_build_model_requires_a_server_url():
    with pytest.raises(RuntimeError):
        build_model("Qwen/Qwen3.5-9B", None)


def _request() -> LlmRequest:
    declaration = types.FunctionDeclaration(
        name="get_book_excerpt",
        description="Read a passage.",
        parameters_json_schema={
            "type": "object",
            "properties": {"book": {"type": "string"}},
            "required": ["book"],
        },
    )
    return LlmRequest(
        model="Qwen/Qwen3.5-9B",
        contents=[
            types.Content(role="user", parts=[types.Part(text="What do you make of it?")]),
            types.Content(role="model", parts=[types.Part(
                function_call=types.FunctionCall(name="get_book_excerpt", args={"book": "Dracula"}, id="c1")
            )]),
            types.Content(role="user", parts=[types.Part(
                function_response=types.FunctionResponse(name="get_book_excerpt", id="c1", response={"result": "the passage"})
            )]),
        ],
        config=types.GenerateContentConfig(
            system_instruction="You are Kai.",
            tools=[types.Tool(function_declarations=[declaration])],
        ),
    )


def test_payload_carries_persona_tools_and_the_tool_result():
    payload = to_chat_payload("Qwen/Qwen3.5-9B", _request())
    roles = [m["role"] for m in payload["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    assert payload["messages"][0]["content"] == "You are Kai."
    assert payload["messages"][2]["tool_calls"][0]["function"]["name"] == "get_book_excerpt"
    assert json.loads(payload["messages"][3]["content"])["result"] == "the passage"
    assert payload["tools"][0]["function"]["name"] == "get_book_excerpt"


@pytest.mark.asyncio
async def test_endpoint_model_posts_and_reads_a_tool_call(monkeypatch):
    seen = {}
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "list_books", "arguments": "{}"},
                    }],
                }
            }]
        })

    class Client:
        def __init__(self, **kwargs):
            self._client = real_client(transport=httpx.MockTransport(handler))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            await self._client.aclose()

        async def post(self, url, json):
            return await self._client.post(url, json=json)

    monkeypatch.setattr("club_members.models.httpx.AsyncClient", Client)

    model = EndpointModel(model="Qwen/Qwen3.5-9B", base_url="http://river.example")
    replies = [reply async for reply in model.generate_content_async(_request())]

    assert seen["url"].endswith("/v1/chat/completions")
    assert seen["body"]["model"] == "Qwen/Qwen3.5-9B"
    call = replies[0].content.parts[0].function_call
    assert call.name == "list_books" and call.id == "call_1"

def test_model_auth_headers_follow_the_key(monkeypatch):
    from club_members.models import model_auth_headers

    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    assert model_auth_headers() == {}
    monkeypatch.setenv("MODEL_API_KEY", "secret-key")
    assert model_auth_headers() == {"Authorization": "Bearer secret-key"}