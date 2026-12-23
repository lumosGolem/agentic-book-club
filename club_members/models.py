"""Talks to a self-hosted model over its OpenAI-compatible HTTP API.

vLLM (and anything else that serves ``/v1/chat/completions``) speaks this
shape. We call it with httpx, so the project depends on no model vendor's SDK.
Each club member points ``base_url`` at their own server and ``model`` at the
weights that server loaded.
"""

import json
import logging
import os
from typing import Any

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

logger = logging.getLogger(__name__)

def model_auth_headers() -> dict[str, str]:
    """Bearer header for the model servers, from MODEL_API_KEY (unset in local development)."""
    key = os.environ.get("MODEL_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}

class EndpointModel(BaseLlm):
    """One open model, reached at ``base_url`` (no trailing path needed)."""

    base_url: str
    timeout_s: float = 120

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False):
        payload = to_chat_payload(self.model, llm_request)
        #async with httpx.AsyncClient(timeout=self.timeout_s) as client:
        async with httpx.AsyncClient(timeout=self.timeout_s, headers=model_auth_headers()) as client:
            response = await client.post(
                self.base_url.rstrip("/") + "/v1/chat/completions", json=payload
            )
            response.raise_for_status()
        # One complete reply. ADK runs the tool loop around whatever we yield.
        yield response_to_llm(response.json())


def build_model(model_id: str, base_url: str | None) -> EndpointModel:
    if not base_url:
        raise RuntimeError(
            f"No server URL for {model_id}. Set the member's *_MODEL_URL "
            "(Modal sets these from the model servers when a session starts)."
        )
    return EndpointModel(model=model_id, base_url=base_url)


# --- request: ADK -> chat completions ---------------------------------------

def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    parts = getattr(value, "parts", None)
    if parts:
        return "\n".join(part.text for part in parts if getattr(part, "text", None))
    return str(value)


def _content_to_messages(content: types.Content) -> list[dict]:
    role = content.role or "user"
    if role == "model":
        role = "assistant"

    messages: list[dict] = []
    tool_calls: list[dict] = []
    texts: list[str] = []

    for part in content.parts or []:
        if part.function_call:
            tool_calls.append({
                "id": part.function_call.id or part.function_call.name or "call",
                "type": "function",
                "function": {
                    "name": part.function_call.name,
                    "arguments": json.dumps(part.function_call.args or {}),
                },
            })
        elif part.function_response:
            messages.append({
                "role": "tool",
                "tool_call_id": part.function_response.id or part.function_response.name or "call",
                "content": json.dumps(part.function_response.response or {}),
            })
        elif part.text:
            texts.append(part.text)

    text = "\n".join(texts)
    if role == "assistant" and (text or tool_calls):
        message: dict = {"role": "assistant", "content": text or None}
        if tool_calls:
            message["tool_calls"] = tool_calls
        messages.append(message)
    elif text and role in ("user", "system"):
        messages.append({"role": role, "content": text})
    return messages


def _tools(llm_request: LlmRequest) -> list[dict]:
    tools = []
    for tool in llm_request.config.tools or []:
        for declaration in getattr(tool, "function_declarations", None) or []:
            if not declaration.name:
                continue
            schema = declaration.parameters_json_schema or {"type": "object", "properties": {}}
            tools.append({
                "type": "function",
                "function": {
                    "name": declaration.name,
                    "description": declaration.description or "",
                    "parameters": schema,
                },
            })
    return tools


def to_chat_payload(model: str, llm_request: LlmRequest) -> dict:
    messages: list[dict] = []
    system = _text(llm_request.config.system_instruction)
    if system:
        messages.append({"role": "system", "content": system})
    for content in llm_request.contents:
        messages.extend(_content_to_messages(content))

    payload: dict = {"model": model, "messages": messages, "temperature": 0.7, "frequency_penalty": 0.5,}
    tools = _tools(llm_request)
    if tools:
        payload["tools"] = tools
    return payload


# --- response: chat completions -> ADK --------------------------------------

def response_to_llm(body: dict) -> LlmResponse:
    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"Model returned no choices: {body}")
    message = choices[0].get("message") or {}

    parts: list[types.Part] = []
    if message.get("content"):
        parts.append(types.Part(text=message["content"]))
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        raw_args = function.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except json.JSONDecodeError:
            logger.warning("Could not parse tool arguments: %s", raw_args)
            args = {}
        parts.append(types.Part(
            function_call=types.FunctionCall(
                name=function.get("name"), args=args, id=call.get("id")
            )
        ))
    return LlmResponse(
        content=types.Content(role="model", parts=parts),
        partial=False,
        turn_complete=True,
    )
