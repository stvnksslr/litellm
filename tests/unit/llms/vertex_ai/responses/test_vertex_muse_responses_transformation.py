import json
import re
from pathlib import Path
from typing import Final
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlparse

import httpx
import pytest
import respx
from google.oauth2.credentials import Credentials
from openai.types.responses import ToolParam
from pydantic import TypeAdapter
from pytest_mock import MockerFixture

import litellm
from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler
from litellm.responses.streaming_iterator import ResponsesAPIStreamingIterator
from litellm.types.llms.openai import ResponsesAPIResponse
from litellm.utils import ProviderConfigManager

MODELS: Final = ("muse-wonder-1.0", "muse-ember-1.0", "muse-spark-1.3")
ENDPOINT: Final = (
    "https://aiplatform.googleapis.com/v1/projects/unit-project/locations/global/publishers/meta/v1/responses"
)
GATEWAY_ENDPOINT: Final = ENDPOINT.replace("https://aiplatform.googleapis.com", "https://vertex-gateway.example")
ROOT: Final = Path(__file__).parents[5]
CATALOG: Final = TypeAdapter(dict[str, dict[str, object]])
FIELDS: Final = TypeAdapter(dict[str, object])
pytestmark: Final = pytest.mark.usefixtures("local_model_cost_map")


def _response(model: str) -> dict[str, object]:
    return {
        "id": "resp_muse",
        "object": "response",
        "created_at": 1_700_000_000,
        "model": model,
        "status": "completed",
        "output": [
            {
                "id": "msg_muse",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Hello", "annotations": []}],
            }
        ],
        "usage": {"input_tokens": 7, "output_tokens": 2, "total_tokens": 9},
        "parallel_tool_calls": True,
        "tools": [],
        "tool_choice": "auto",
    }


def _event_stream(model: str) -> str:
    events: Final = (
        {"type": "response.created", "response": {**_response(model), "status": "in_progress", "output": []}},
        {
            "type": "response.output_text.delta",
            "item_id": "msg_muse",
            "output_index": 0,
            "content_index": 0,
            "delta": "Hello",
        },
        {"type": "response.completed", "response": _response(model)},
    )
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events)


@pytest.fixture(autouse=True)
def google_credentials(mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.delenv("VERTEXAI_CREDENTIALS", raising=False)
    credentials: Final = mocker.Mock(
        spec=Credentials, token="unit-token", expired=False, quota_project_id=None, requires_scopes=False
    )
    mocker.patch("google.auth.default", return_value=(credentials, "unit-project"))
    return credentials


@pytest.mark.parametrize("model", MODELS)
def test_muse_responses_select_a_native_vertex_adapter_only_under_the_meta_publisher(model: str) -> None:
    assert ProviderConfigManager.get_provider_responses_api_config("vertex_ai", f"meta/{model}") is not None
    assert ProviderConfigManager.get_provider_responses_api_config("vertex_ai", model) is None
    assert ProviderConfigManager.get_provider_responses_api_config("vertex_ai", "gemini-4-argon") is None


@pytest.mark.asyncio
async def test_muse_responses_websocket_streams_a_turn_over_the_vertex_http_endpoint(
    respx_mock: respx.MockRouter,
) -> None:
    model: Final = "muse-wonder-1.0"
    route: Final = respx_mock.post(ENDPOINT).mock(
        return_value=httpx.Response(200, text=_event_stream(model), headers={"content-type": "text/event-stream"})
    )
    websocket: Final = Mock(send_text=AsyncMock(), receive_text=AsyncMock(side_effect=ConnectionError))
    client: Final = AsyncHTTPHandler(transport=httpx.AsyncHTTPTransport())
    try:
        await litellm._aresponses_websocket(
            model=f"vertex_ai/meta/{model}",
            websocket=websocket,
            vertex_project="unit-project",
            first_message=json.dumps({"type": "response.create", "input": "Say hello", "store": False}),
            client=client,
        )
    finally:
        await client.close()
    sent: Final = tuple(FIELDS.validate_json(call.args[0]) for call in websocket.send_text.await_args_list)
    assert FIELDS.validate_json(route.calls.last.request.content)["model"] == model
    assert [event["type"] for event in sent] == [
        "response.created",
        "response.output_text.delta",
        "response.completed",
    ]


@pytest.mark.parametrize("model", MODELS)
def test_muse_metadata_resolves_the_vertex_entry_and_bundled_fallback(model: str) -> None:
    key: Final = f"vertex_ai/meta/{model}"
    main: Final = CATALOG.validate_json((ROOT / "model_prices_and_context_window.json").read_bytes())[key]
    backup: Final = CATALOG.validate_json((ROOT / "litellm/model_prices_and_context_window_backup.json").read_bytes())[
        key
    ]
    info: Final = litellm.get_model_info(key)
    assert main == backup
    assert info["key"] == key
    assert info["mode"] == "responses"
    assert info["max_input_tokens"] == main["max_input_tokens"]
    assert litellm.supports_reasoning(key) is True
    assert litellm.supports_function_calling(key) is True


@pytest.mark.parametrize("model", MODELS)
def test_muse_responses_send_google_auth_and_a_bare_model_to_the_global_endpoint(
    model: str, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    response: Final = litellm.responses(
        model=f"vertex_ai/meta/{model}",
        input="Say hello",
        vertex_project="unit-project",
        max_output_tokens=32,
        reasoning={"effort": "high"},
        store=False,
        num_retries=0,
    )
    request: Final = route.calls.last.request
    assert request.headers["authorization"] == "Bearer unit-token"
    assert FIELDS.validate_json(request.content) == {
        "model": model,
        "input": "Say hello",
        "max_output_tokens": 32,
        "reasoning": {"effort": "high"},
        "store": False,
    }
    assert response.output_text == "Hello"
    assert response.usage is not None
    assert response.usage.total_tokens == 9


@pytest.mark.asyncio
@pytest.mark.parametrize("model", MODELS)
async def test_muse_async_streaming_preserves_output_and_completed_usage(
    model: str, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(
        return_value=httpx.Response(200, text=_event_stream(model), headers={"content-type": "text/event-stream"})
    )
    client: Final = AsyncHTTPHandler(transport=httpx.AsyncHTTPTransport())
    try:
        stream: Final = await litellm.aresponses(
            model=f"vertex_ai/meta/{model}",
            input="Say hello",
            vertex_project="unit-project",
            stream=True,
            store=False,
            num_retries=0,
            client=client,
        )
        chunks: Final = tuple([chunk async for chunk in stream])
    finally:
        await client.close()
    deltas: Final = tuple(chunk.delta for chunk in chunks if chunk.type == "response.output_text.delta")
    completed: Final = tuple(chunk for chunk in chunks if chunk.type == "response.completed")
    assert deltas == ("Hello",)
    assert len(completed) == 1
    assert completed[0].response.usage.total_tokens == 9
    assert FIELDS.validate_json(route.calls.last.request.content)["model"] == model


def test_muse_defaults_to_stateless_requests_and_honors_custom_token_prices(respx_mock: respx.MockRouter) -> None:
    model: Final = "vertex_ai/meta/muse-wonder-1.0"
    input_rate: Final = 0.001
    output_rate: Final = 0.002
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    response: Final = litellm.responses(
        model=model,
        input="Say hello",
        vertex_project="unit-project",
        input_cost_per_token=input_rate,
        output_cost_per_token=output_rate,
        num_retries=0,
    )
    assert FIELDS.validate_json(route.calls.last.request.content)["store"] is False
    assert response.hidden_params["response_cost"] == pytest.approx(7 * input_rate + 2 * output_rate)


def test_muse_refuses_server_side_response_storage() -> None:
    with pytest.raises(litellm.UnsupportedParamsError, match="stateless"):
        litellm.responses(
            model="vertex_ai/meta/muse-wonder-1.0",
            input="Say hello",
            vertex_project="unit-project",
            store=True,
            num_retries=0,
        )


def test_muse_drop_params_sends_store_false_instead_of_refusing(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    litellm.responses(
        model="vertex_ai/meta/muse-wonder-1.0",
        input="Say hello",
        vertex_project="unit-project",
        store=True,
        drop_params=True,
        num_retries=0,
    )
    assert FIELDS.validate_json(route.calls.last.request.content)["store"] is False


@pytest.mark.parametrize(
    ("model", "input_tokens", "price_suffix"),
    tuple((model, 47, "") for model in MODELS)
    + (("muse-ember-1.0", 200_000, ""), ("muse-ember-1.0", 200_001, "_above_200k_tokens")),
)
def test_muse_reports_catalog_cost_for_uncached_cached_and_output_tokens(
    model: str, input_tokens: int, price_suffix: str, respx_mock: respx.MockRouter
) -> None:
    key: Final = f"vertex_ai/meta/{model}"
    entry: Final = FIELDS.validate_python(litellm.model_cost[key])
    cached_tokens: Final = 11
    output_tokens: Final = 13
    usage: Final = {
        "input_tokens": input_tokens,
        "input_tokens_details": {"cached_tokens": cached_tokens},
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }
    respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json={**_response(model), "usage": usage}))
    response: Final = litellm.responses(model=key, input="Say hello", vertex_project="unit-project", num_retries=0)
    input_rate: Final = TypeAdapter(float).validate_python(entry[f"input_cost_per_token{price_suffix}"])
    cached_rate: Final = TypeAdapter(float).validate_python(entry[f"cache_read_input_token_cost{price_suffix}"])
    output_rate: Final = TypeAdapter(float).validate_python(entry[f"output_cost_per_token{price_suffix}"])
    expected: Final = (
        (input_tokens - cached_tokens) * input_rate + cached_tokens * cached_rate + output_tokens * output_rate
    )
    assert response.hidden_params["response_cost"] == pytest.approx(expected)


def test_muse_chat_completions_bridge_uses_the_native_responses_endpoint(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    response: Final = litellm.completion(
        model="vertex_ai/meta/muse-wonder-1.0",
        messages=[{"role": "user", "content": "Say hello"}],
        vertex_project="unit-project",
        max_tokens=32,
        num_retries=0,
    )
    assert route.called
    assert response.choices[0].message.content == "Hello"
    assert response.usage.total_tokens == 9


@pytest.mark.parametrize("model", ["muse-spark-9.9", "muse-nova-1.0"])
def test_muse_chat_completions_bridge_covers_models_missing_from_the_cost_map(
    model: str, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    response: Final = litellm.completion(
        model=f"vertex_ai/meta/{model}",
        messages=[{"role": "user", "content": "Say hello"}],
        vertex_project="unit-project",
        num_retries=0,
    )
    assert FIELDS.validate_json(route.calls.last.request.content)["model"] == model
    assert response.choices[0].message.content == "Hello"


@pytest.mark.parametrize("surface", ["responses", "chat"])
@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("choice", ["auto", "none", "required", {"type": "function", "name": "report_number"}])
def test_muse_drop_params_preserves_disabled_tools_and_downgrades_forced_choices(
    model: str, surface: str, choice: str | dict[str, str], respx_mock: respx.MockRouter
) -> None:
    tool: Final = {
        "type": "function",
        "name": "report_number",
        "description": "Report the fixture number.",
        "parameters": {"type": "object", "properties": {"number": {"type": "integer"}}, "required": ["number"]},
    }
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    if surface == "responses":
        litellm.responses(
            model=f"vertex_ai/meta/{model}",
            input="Report number 7.",
            tools=[tool],
            tool_choice=choice,
            vertex_project="unit-project",
            drop_params=True,
            num_retries=0,
        )
    else:
        chat_tool: Final = {
            "type": "function",
            "function": {key: value for key, value in tool.items() if key != "type"},
        }
        chat_choice: Final = (
            {"type": "function", "function": {"name": choice["name"]}} if isinstance(choice, dict) else choice
        )
        litellm.completion(
            model=f"vertex_ai/meta/{model}",
            messages=[{"role": "user", "content": "Report number 7."}],
            tools=[chat_tool],
            tool_choice=chat_choice,
            vertex_project="unit-project",
            drop_params=True,
            num_retries=0,
        )
    body: Final = FIELDS.validate_json(route.calls.last.request.content)
    wire_tool: Final = tool if surface == "responses" else {**tool, "strict": None}
    assert body.get("tool_choice") == "auto"
    assert body.get("tools", []) == ([] if choice == "none" else [wire_tool])


def _sent_tools(route: respx.Route, tools: list[dict[str, object]], drop_params: bool) -> object:
    litellm.responses(
        model="vertex_ai/meta/muse-ember-1.0",
        input="Say hello",
        tools=tools,
        vertex_project="unit-project",
        drop_params=drop_params,
        num_retries=0,
    )
    return FIELDS.validate_json(route.calls.last.request.content).get("tools")


@pytest.mark.parametrize(
    "builtin",
    [
        {"type": "web_search", "external_web_access": False},
        {"type": "custom", "name": "apply_patch", "description": "Apply a patch."},
        {"type": "local_shell"},
        {"type": "mcp", "server_label": "docs", "server_url": "https://mcp.example", "require_approval": "never"},
    ],
)
@pytest.mark.parametrize("drop_params", [True, False])
def test_muse_drop_params_omits_builtin_tools_vertex_refuses(
    builtin: dict[str, object], drop_params: bool, respx_mock: respx.MockRouter
) -> None:
    accepted: Final = [
        {"type": "function", "name": "get_time", "description": "Get the time.", "parameters": {"type": "object"}},
        {
            "type": "namespace",
            "name": "docs",
            "description": "Docs tools.",
            "tools": [{"type": "function", "name": "lookup", "description": "Look up a page.", "parameters": {}}],
        },
    ]
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-ember-1.0")))
    if not drop_params:
        with pytest.raises(litellm.UnsupportedParamsError, match="only function and namespace tools"):
            _sent_tools(route, [builtin, *accepted], drop_params)
        with pytest.raises(litellm.UnsupportedParamsError, match="only function and namespace tools"):
            _sent_tools(route, [builtin], drop_params)
        assert not route.called
        return
    with_accepted: Final = _sent_tools(route, [builtin, *accepted], drop_params)
    alone: Final = _sent_tools(route, [builtin], drop_params)
    assert (with_accepted, alone) == (accepted, None)


def _docs_namespace(*members: dict[str, object]) -> dict[str, object]:
    return {"type": "namespace", "name": "docs", "description": "Docs tools.", "tools": list(members)}


@pytest.mark.parametrize(
    "refused_member, refused_type",
    [
        ({"type": "custom", "name": "apply_patch", "description": "Apply a patch."}, "custom"),
        ({"name": "lookup_raw", "description": "Look up a raw page.", "parameters": {}}, "None"),
    ],
    ids=["custom", "no_type"],
)
@pytest.mark.parametrize("drop_params", [True, False])
def test_muse_treats_a_namespace_member_vertex_refuses_like_a_top_level_builtin(
    refused_member: dict[str, object], refused_type: str, drop_params: bool, respx_mock: respx.MockRouter
) -> None:
    get_time: Final = {"type": "function", "name": "get_time", "description": "Get the time.", "parameters": {}}
    lookup: Final = {"type": "function", "name": "lookup", "description": "Look up a page.", "parameters": {}}
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-ember-1.0")))
    if not drop_params:
        with pytest.raises(litellm.UnsupportedParamsError, match=f"got {refused_type}\\."):
            _sent_tools(route, [get_time, _docs_namespace(lookup, refused_member)], drop_params)
        assert not route.called
        return
    mixed: Final = _sent_tools(route, [get_time, _docs_namespace(lookup, refused_member)], drop_params)
    only_refused: Final = _sent_tools(route, [get_time, _docs_namespace(refused_member)], drop_params)
    assert (mixed, only_refused) == ([get_time, _docs_namespace(lookup)], [get_time])


NAMESPACED_TOOLS: Final[list[ToolParam]] = [
    {
        "type": "namespace",
        "name": "mcp__weather",
        "description": "Weather tools.",
        "tools": [{"type": "function", "name": "get_weather", "description": "Get the weather.", "parameters": {}}],
    },
    {
        "type": "function",
        "name": "weather.get_forecast",
        "description": "Get the forecast.",
        "parameters": {},
        "strict": None,
    },
]
MUSE_CALLS: Final = tuple(
    {"type": "function_call", "id": f"fc_{n}", "call_id": f"call_{n}", "name": name, "arguments": "{}"}
    for n, name in enumerate(("mcp__weather.get_weather", "weather.get_forecast", "mcp__other.get_weather"))
)
CLIENT_CALLS: Final = (
    ("mcp__weather", "get_weather"),
    (None, "weather.get_forecast"),
    (None, "mcp__other.get_weather"),
)


def _call_names(items: object) -> tuple[tuple[object, object], ...]:
    fields: Final = (FIELDS.validate_python(item) for item in TypeAdapter(tuple[object, ...]).validate_python(items))
    return tuple((item.get("namespace"), item.get("name")) for item in fields if item.get("type") == "function_call")


def test_muse_returns_declared_namespace_member_calls_under_their_namespace(respx_mock: respx.MockRouter) -> None:
    respx_mock.post(ENDPOINT).mock(
        return_value=httpx.Response(
            200,
            json={**_response("muse-spark-1.3"), "output": [{**call, "status": "completed"} for call in MUSE_CALLS]},
        )
    )
    response: Final = litellm.responses(
        model="vertex_ai/meta/muse-spark-1.3",
        input="Weather in Paris?",
        tools=NAMESPACED_TOOLS,
        vertex_project="unit-project",
        num_retries=0,
    )
    assert isinstance(response, ResponsesAPIResponse)
    assert _call_names(FIELDS.validate_python(response.model_dump())["output"]) == CLIENT_CALLS


@pytest.mark.asyncio
async def test_muse_streams_declared_namespace_member_calls_under_their_namespace(
    respx_mock: respx.MockRouter,
) -> None:
    done: Final = tuple({**call, "status": "completed"} for call in MUSE_CALLS)
    events: Final = (
        *(
            {"type": "response.output_item.added", "output_index": n, "item": {**call, "status": "in_progress"}}
            for n, call in enumerate(MUSE_CALLS)
        ),
        *({"type": "response.output_item.done", "output_index": n, "item": call} for n, call in enumerate(done)),
        {"type": "response.completed", "response": {**_response("muse-spark-1.3"), "output": list(done)}},
    )
    respx_mock.post(ENDPOINT).mock(
        return_value=httpx.Response(
            200,
            text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
            headers={"content-type": "text/event-stream"},
        )
    )
    client: Final = AsyncHTTPHandler(transport=httpx.AsyncHTTPTransport())
    try:
        stream: Final = await litellm.aresponses(
            model="vertex_ai/meta/muse-spark-1.3",
            input="Weather in Paris?",
            tools=NAMESPACED_TOOLS,
            vertex_project="unit-project",
            stream=True,
            num_retries=0,
            client=client,
        )
        assert isinstance(stream, ResponsesAPIStreamingIterator)
        chunks: Final = tuple([FIELDS.validate_python(chunk.model_dump()) async for chunk in stream])
    finally:
        await client.close()
    added: Final = _call_names(chunk["item"] for chunk in chunks if chunk["type"] == "response.output_item.added")
    finished: Final = _call_names(chunk["item"] for chunk in chunks if chunk["type"] == "response.output_item.done")
    completed: Final = next(chunk["response"] for chunk in chunks if chunk["type"] == "response.completed")
    assert (added, finished, _call_names(FIELDS.validate_python(completed)["output"])) == (CLIENT_CALLS,) * 3


@pytest.mark.parametrize("choice", ["none", "required", {"type": "function", "name": "report_number"}])
@pytest.mark.parametrize("model", MODELS)
def test_muse_rejects_unsupported_tool_choices_before_contacting_vertex(
    model: str, choice: str | dict[str, str], respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    with pytest.raises(litellm.UnsupportedParamsError, match=r"tool_choice.*auto"):
        litellm.responses(
            model=f"vertex_ai/meta/{model}",
            input="Report number 7.",
            tool_choice=choice,
            vertex_project="unit-project",
            drop_params=False,
            num_retries=0,
        )
    assert not route.called


def test_muse_accepts_nested_workload_identity_credentials(respx_mock: respx.MockRouter, mocker: MockerFixture) -> None:
    credential_type: Final = mocker.patch("google.auth.identity_pool.Credentials")
    credential_type.from_info.return_value = mocker.Mock(
        spec=Credentials, token="wif-token", expired=False, quota_project_id=None, requires_scopes=False
    )
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    response: Final = litellm.responses(
        model="vertex_ai/meta/muse-wonder-1.0",
        input="Say hello",
        vertex_project="unit-project",
        vertex_credentials={
            "type": "external_account",
            "audience": "unit-audience",
            "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
            "token_url": "https://sts.googleapis.com/v1/token",
            "credential_source": {"file": "/unit/subject.token"},
        },
        num_retries=0,
    )
    assert route.calls.last.request.headers["authorization"] == "Bearer wif-token"
    assert response.output_text == "Hello"


@pytest.mark.parametrize(("field", "value"), [("background", True), ("previous_response_id", "resp_unit")])
def test_muse_drop_params_omits_server_side_state_fields(
    field: str, value: object, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    litellm.responses(
        model="vertex_ai/meta/muse-wonder-1.0",
        input="Say hello",
        vertex_project="unit-project",
        drop_params=True,
        num_retries=0,
        **{field: value},
    )
    assert field not in FIELDS.validate_json(route.calls.last.request.content)


@pytest.mark.parametrize("location", ["us-central1", "europe-west4"])
def test_muse_rejects_a_regional_location_before_contacting_vertex(location: str, respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    with pytest.raises(litellm.UnsupportedParamsError, match="global location"):
        litellm.responses(
            model="vertex_ai/meta/muse-wonder-1.0",
            input="Say hello",
            vertex_project="unit-project",
            vertex_location=location,
            num_retries=0,
        )
    assert not route.called


@pytest.mark.parametrize("location", [None, "global"])
def test_muse_accepts_the_global_location(location: str | None, respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    litellm.responses(
        model="vertex_ai/meta/muse-wonder-1.0",
        input="Say hello",
        vertex_project="unit-project",
        vertex_location=location,
        num_retries=0,
    )
    assert route.called


@pytest.mark.parametrize(
    ("api_base", "gateway"),
    [
        ("https://vertex-gateway.example", "https://vertex-gateway.example"),
        ("https://vertex-gateway.example/v1/", "https://vertex-gateway.example"),
        ("https://vertex-gateway.example/google-vertex/v1", "https://vertex-gateway.example/google-vertex"),
        ("https://vertex-gateway.example/google-vertex?tenant=a", "https://vertex-gateway.example/google-vertex"),
        (GATEWAY_ENDPOINT.removesuffix("/responses"), "https://vertex-gateway.example"),
        (GATEWAY_ENDPOINT, "https://vertex-gateway.example"),
        (ENDPOINT.removesuffix("/publishers/meta/v1/responses"), "https://aiplatform.googleapis.com"),
        (
            "https://vertex-gateway.example/google-vertex/v1/projects/unit-project/locations/global/endpoints/openapi/",
            "https://vertex-gateway.example/google-vertex",
        ),
    ],
)
def test_muse_sends_a_custom_api_base_to_the_meta_responses_path(
    api_base: str, gateway: str, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT.replace("https://aiplatform.googleapis.com", gateway)).mock(
        return_value=httpx.Response(200, json=_response("muse-wonder-1.0"))
    )
    response: Final = litellm.responses(
        model="vertex_ai/meta/muse-wonder-1.0",
        input="Say hello",
        vertex_project="unit-project",
        api_base=api_base,
        num_retries=0,
    )
    assert route.calls.last.request.url.query.decode() == urlparse(api_base).query
    assert response.output_text == "Hello"


def test_muse_drop_params_sends_a_regional_location_to_the_global_endpoint(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-wonder-1.0")))
    litellm.responses(
        model="vertex_ai/meta/muse-wonder-1.0",
        input="Say hello",
        vertex_project="unit-project",
        vertex_location="us-central1",
        drop_params=True,
        num_retries=0,
    )
    assert route.called


@pytest.mark.parametrize("prefix", ["vertex", "vertex_ai"])
def test_muse_chat_completions_bridge_authenticates_with_the_deployment_credentials(
    prefix: str, respx_mock: respx.MockRouter, mocker: MockerFixture
) -> None:
    deployment_credentials: Final = mocker.Mock(
        spec=Credentials, token=f"{prefix}-token", expired=False, quota_project_id=None, requires_scopes=False
    )
    credential_type: Final = mocker.patch("google.auth.identity_pool.Credentials")
    credential_type.from_info.return_value = deployment_credentials
    route: Final = respx_mock.post(ENDPOINT.replace("unit-project", f"{prefix}-project")).mock(
        return_value=httpx.Response(200, json=_response("muse-ember-1.0"))
    )
    response: Final = litellm.completion(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[{"role": "user", "content": "Say hello"}],
        num_retries=0,
        **{
            f"{prefix}_project": f"{prefix}-project",
            f"{prefix}_credentials": {
                "type": "external_account",
                "audience": f"{prefix}-audience",
                "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
                "token_url": "https://sts.googleapis.com/v1/token",
                "credential_source": {"file": "/unit/subject.token"},
            },
        },
    )
    request: Final = route.calls.last.request
    assert request.headers["authorization"] == f"Bearer {prefix}-token"
    assert credential_type.from_info.call_args.args[0]["audience"] == f"{prefix}-audience"
    assert (
        not {"vertex_project", "vertex_credentials", "vertex_location"} & FIELDS.validate_json(request.content).keys()
    )
    assert response.choices[0].message.content == "Hello"


def test_muse_chat_completions_bridge_rejects_a_regional_deployment_location(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-ember-1.0")))
    with pytest.raises(litellm.UnsupportedParamsError, match="global location"):
        litellm.completion(
            model="vertex_ai/meta/muse-ember-1.0",
            messages=[{"role": "user", "content": "Say hello"}],
            vertex_project="unit-project",
            vertex_location="us-central1",
            num_retries=0,
        )
    assert not route.called


@pytest.mark.parametrize("param", [{"stop": ["END"]}, {"seed": 7}, {"n": 2}, {"logprobs": True}])
def test_muse_chat_completions_bridge_refuses_params_it_cannot_forward(
    param: dict[str, object], respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-ember-1.0")))
    with pytest.raises(litellm.UnsupportedParamsError):
        litellm.completion(
            model="vertex_ai/meta/muse-ember-1.0",
            messages=[{"role": "user", "content": "Say hello"}],
            vertex_project="unit-project",
            num_retries=0,
            **param,
        )
    assert not route.called
    litellm.completion(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[{"role": "user", "content": "Say hello"}],
        vertex_project="unit-project",
        drop_params=True,
        num_retries=0,
        **param,
    )
    assert route.called


def test_muse_chat_completions_bridge_forwards_user_and_reasoning_effort(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-ember-1.0")))
    litellm.completion(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[{"role": "user", "content": "Say hello"}],
        vertex_project="unit-project",
        user="unit-user",
        reasoning_effort="low",
        num_retries=0,
    )
    body: Final = FIELDS.validate_json(route.calls.last.request.content)
    assert body["user"] == "unit-user"
    assert body["reasoning"] == {"effort": "low"}


@pytest.mark.parametrize("surface", ["responses", "chat"])
def test_muse_refuses_automatic_truncation_unless_dropped(surface: str, respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-ember-1.0")))

    def call(**kwargs: object) -> None:
        if surface == "responses":
            _ = litellm.responses(model="vertex_ai/meta/muse-ember-1.0", input="Say hello", **kwargs)
        else:
            _ = litellm.completion(
                model="vertex_ai/meta/muse-ember-1.0", messages=[{"role": "user", "content": "Say hello"}], **kwargs
            )

    with pytest.raises(litellm.UnsupportedParamsError, match="truncation"):
        call(vertex_project="unit-project", truncation="auto", num_retries=0)
    assert not route.called
    call(vertex_project="unit-project", truncation="auto", drop_params=True, num_retries=0)
    assert "truncation" not in FIELDS.validate_json(route.calls.last.request.content)
    call(vertex_project="unit-project", truncation="disabled", num_retries=0)
    assert FIELDS.validate_json(route.calls.last.request.content)["truncation"] == "disabled"


def test_muse_keeps_the_routed_model_when_extra_body_names_another(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-spark-1.3")))
    _ = litellm.responses(
        model="vertex_ai/meta/muse-spark-1.3",
        input="Say hello",
        vertex_project="unit-project",
        extra_body={"model": "muse-wonder-1.0", "metadata": {"k": "v"}},
        num_retries=0,
    )
    body: Final = FIELDS.validate_json(route.calls.last.request.content)
    assert body["model"] == "muse-spark-1.3"
    assert body["metadata"] == {"k": "v"}


@pytest.mark.parametrize("model", MODELS)
def test_muse_chat_completions_bridge_forwards_a_pdf_file_part(model: str, respx_mock: respx.MockRouter) -> None:
    pdf: Final = {"file_data": "data:application/pdf;base64,JVBERi0xLjQK", "filename": "unit.pdf"}
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    response: Final = litellm.completion(
        model=f"vertex_ai/meta/{model}",
        messages=[{"role": "user", "content": [{"type": "text", "text": "Summarize"}, {"type": "file", "file": pdf}]}],
        vertex_project="unit-project",
        num_retries=0,
    )
    assert FIELDS.validate_json(route.calls.last.request.content)["input"] == [
        {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Summarize"}, {"type": "input_file", **pdf}],
        }
    ]
    assert response.choices[0].message.content == "Hello"
    assert litellm.get_model_info(f"vertex_ai/meta/{model}")["supports_pdf_input"] is True


def test_muse_chat_completions_bridge_falls_back_to_the_alias_when_the_project_is_blank(
    respx_mock: respx.MockRouter,
) -> None:
    route: Final = respx_mock.post(ENDPOINT.replace("unit-project", "alias-project")).mock(
        return_value=httpx.Response(200, json=_response("muse-ember-1.0"))
    )
    response: Final = litellm.completion(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[{"role": "user", "content": "Say hello"}],
        vertex_project="",
        vertex_ai_project="alias-project",
        num_retries=0,
    )
    assert route.called
    assert response.choices[0].message.content == "Hello"


def _row_levels(model: str, supported: bool) -> tuple[str, ...]:
    row: Final = CATALOG.validate_json((ROOT / "model_prices_and_context_window.json").read_bytes())[
        f"vertex_ai/meta/{model}"
    ]
    return tuple(
        level
        for level in ("none", "minimal", "low", "medium", "high", "xhigh", "max")
        if row.get(f"supports_{level}_reasoning_effort", True) is supported
    )


def _effort_cases(supported: bool) -> tuple[tuple[str, str], ...]:
    return tuple((model, level) for model in MODELS for level in _row_levels(model, supported))


def _call_with_effort(surface: str, model: str, level: str, **kwargs: object) -> None:
    if surface == "responses":
        _ = litellm.responses(
            model=f"vertex_ai/meta/{model}", input="Say hello", reasoning={"effort": level, "summary": "auto"}, **kwargs
        )
        return
    _ = litellm.completion(
        model=f"vertex_ai/meta/{model}",
        messages=[{"role": "user", "content": "Say hello"}],
        reasoning_effort=level,
        **kwargs,
    )


@pytest.mark.parametrize("surface", ["responses", "chat"])
@pytest.mark.parametrize(("model", "level"), _effort_cases(supported=False))
def test_muse_drops_a_reasoning_effort_its_row_refuses_only_under_drop_params(
    surface: str, model: str, level: str, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    with pytest.raises(litellm.UnsupportedParamsError, match=level):
        _call_with_effort(surface, model, level, vertex_project="unit-project", num_retries=0)
    assert not route.called
    _call_with_effort(surface, model, level, vertex_project="unit-project", drop_params=True, num_retries=0)
    assert "effort" not in FIELDS.validate_python(
        FIELDS.validate_json(route.calls.last.request.content).get("reasoning") or {}
    )


@pytest.mark.parametrize(("model", "level"), _effort_cases(supported=True))
def test_muse_forwards_a_reasoning_effort_its_row_accepts(model: str, level: str, respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    _call_with_effort("responses", model, level, vertex_project="unit-project", num_retries=0)
    assert FIELDS.validate_json(route.calls.last.request.content)["reasoning"] == {"effort": level, "summary": "auto"}


def test_muse_messages_drop_disabled_thinking_under_drop_params(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response("muse-ember-1.0")))
    _ = litellm.anthropic.messages.create(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[{"role": "user", "content": "Say hello"}],
        max_tokens=64,
        thinking={"type": "disabled"},
        vertex_project="unit-project",
        drop_params=True,
    )
    assert route.called
    assert "effort" not in FIELDS.validate_python(
        FIELDS.validate_json(route.calls.last.request.content).get("reasoning") or {}
    )


@pytest.mark.parametrize("model", MODELS)
def test_muse_reaches_its_responses_endpoint_when_the_chat_completions_bridge_is_requested(
    model: str, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(return_value=httpx.Response(200, json=_response(model)))
    response: Final = litellm.responses(
        model=f"vertex_ai/meta/{model}",
        input="Say hello",
        vertex_project="unit-project",
        use_chat_completions_api=True,
        num_retries=0,
    )
    assert route.call_count == 1
    assert response.output_text == "Hello"


_SUMMARY: Final = ({"type": "summary_text", "text": "I should read the file"},)
_THINKING_JSON: Final = json.dumps([{"type": "thinking", "thinking": "I should read the file", "signature": "signed"}])
_REPLAYED: Final = {"type": "reasoning", "summary": [], "encrypted_content": "muse-blob"}


def _thread(*reasoning: dict[str, object]) -> list[dict[str, object]]:
    return [
        {"role": "user", "content": "read the file"},
        *reasoning,
        {"role": "assistant", "content": "The value is 42"},
        {"role": "user", "content": "what was the value?"},
    ]


def _refuse_unreplayable_reasoning(request: httpx.Request) -> httpx.Response:
    """Vertex's replies to replayed reasoning, as observed on muse-ember-1.1 on 2026-12-22."""
    items: Final = FIELDS.validate_json(request.content)["input"]
    assert isinstance(items, list)
    reasoning: Final = tuple(item for item in items if item.get("type") == "reasoning")
    if any(item.get("summary") or item.get("content") or not item.get("encrypted_content") for item in reasoning):
        return _reasoning_refusal("Reasoning input must contain only encrypted_content.")
    if any(item["encrypted_content"] != "muse-blob" for item in reasoning):
        return _reasoning_refusal("The request contains invalid encrypted reasoning.")
    return httpx.Response(200, json=_response("muse-ember-1.0"))


def _reasoning_refusal(message: str) -> httpx.Response:
    error: Final = {
        "message": message,
        "type": "invalid_request_error",
        "param": None,
        "code": "invalid_reasoning_replay",
    }
    return httpx.Response(400, json={"error": error})


@pytest.mark.parametrize(
    ("reasoning", "replayed"),
    [
        pytest.param({"type": "reasoning", "id": "rs_1", "summary": _SUMMARY}, [], id="summary-only"),
        pytest.param(
            {"type": "reasoning", "summary": [], "content": [{"type": "reasoning_text", "text": "read it"}]},
            [],
            id="content-only",
        ),
        pytest.param(
            {"type": "reasoning", "summary": [], "encrypted_content": _THINKING_JSON}, [], id="claude-thinking"
        ),
        pytest.param(
            {"type": "reasoning", "id": "rs_1", "summary": _SUMMARY, "encrypted_content": "muse-blob"},
            [_REPLAYED],
            id="own-with-summary",
        ),
        pytest.param(
            {
                "type": "reasoning",
                "summary": [],
                "content": [{"type": "reasoning_text", "text": "read it"}],
                "encrypted_content": "muse-blob",
            },
            [_REPLAYED],
            id="own-with-content",
        ),
    ],
)
def test_muse_replays_only_its_own_encrypted_reasoning(
    reasoning: dict[str, object], replayed: list[dict[str, object]], respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(side_effect=_refuse_unreplayable_reasoning)
    response: Final = litellm.responses(
        model="vertex_ai/meta/muse-ember-1.0",
        input=_thread(reasoning),
        vertex_project="unit-project",
        store=False,
        num_retries=0,
    )
    assert response.output_text == "Hello"
    assert route.call_count == 1
    assert FIELDS.validate_json(route.calls.last.request.content)["input"] == _thread(*replayed)


def test_muse_resends_once_without_encrypted_reasoning_another_provider_minted(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(side_effect=_refuse_unreplayable_reasoning)
    response: Final = litellm.responses(
        model="vertex_ai/meta/muse-ember-1.0",
        input=_thread({"type": "reasoning", "summary": _SUMMARY, "encrypted_content": "foreign-blob"}),
        vertex_project="unit-project",
        store=False,
        num_retries=0,
    )
    assert response.output_text == "Hello"
    assert route.call_count == 2
    assert FIELDS.validate_json(route.calls.last.request.content)["input"] == _thread()


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["responses", "chat", "messages"])
async def test_a_session_survives_falling_back_to_muse(
    surface: str, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True)
    litellm.in_memory_llm_clients_cache.flush_cache()
    respx_mock.post(url__startswith="https://primary.example").mock(return_value=httpx.Response(500, text="down"))
    muse: Final = respx_mock.post(ENDPOINT).mock(side_effect=_refuse_unreplayable_reasoning)
    router: Final = litellm.Router(
        model_list=[
            {
                "model_name": "primary",
                "litellm_params": {
                    "model": "hosted_vllm/open-model",
                    "api_base": "https://primary.example/v1",
                    "api_key": "<API_KEY>",
                },
            },
            {
                "model_name": "backup",
                "litellm_params": {"model": "vertex_ai/meta/muse-ember-1.0", "vertex_project": "unit-project"},
            },
        ],
        fallbacks=[{"primary": ["backup"]}],
        num_retries=0,
    )
    question: Final = {"role": "user", "content": "read the file"}
    follow_up: Final = {"role": "user", "content": "what was the value?"}
    thinking: Final = {"type": "thinking", "thinking": "I should read the file", "signature": ""}
    if surface == "responses":
        await router.aresponses(
            model="primary", input=_thread({"type": "reasoning", "id": "rs_1", "summary": _SUMMARY}), store=False
        )
    elif surface == "chat":
        answer: Final = {"role": "assistant", "content": "The value is 42", "thinking_blocks": [thinking]}
        await router.acompletion(model="primary", messages=[question, answer, follow_up])
    else:
        blocks: Final = [thinking, {"type": "text", "text": "The value is 42"}]
        await router.aanthropic_messages(
            model="primary",
            messages=[question, {"role": "assistant", "content": blocks}, follow_up],
            max_tokens=64,
        )
    assert muse.call_count == 1
    assert "The value is 42" in muse.calls.last.request.content.decode()


_GATEWAY: Final = "30000000-0000-4000-8000-000000000001"
_SEARCH: Final = f"{_GATEWAY}_search_tools"
_REFUSED_NAMES: Final = (
    _SEARCH,
    f"{_GATEWAY}_execute_tool",
    "_3search",
    "-search",
    "docs.3search",
    "find files",
    "find:files",
    "a" * 65,
    "docs." * 13 + "search",
)
_SCHEMA: Final = {"type": "object", "properties": {"query": {"type": "string"}}}


def _name_is_refused(name: str) -> bool:
    """Vertex's naming rule, as observed on muse-ember-1.1 on 2026-12-22."""
    parts: Final = name.split(".")
    return len(name) > 64 or not all(re.fullmatch(r"_*[a-zA-Z][a-zA-Z0-9_-]*", part) for part in parts)


def _function(name: str) -> dict[str, object]:
    return {"type": "function", "name": name, "description": "Search.", "parameters": _SCHEMA}


def _call(name: str, n: int = 0, **fields: object) -> dict[str, object]:
    return {"type": "function_call", "call_id": f"call_{n}", "name": name, "arguments": "{}", **fields}


def _sent_names(request: httpx.Request) -> tuple[str, ...]:
    body: Final = FIELDS.validate_json(request.content)
    tools: Final = TypeAdapter(tuple[dict[str, object], ...]).validate_python(body.get("tools") or ())
    items: Final = TypeAdapter(tuple[dict[str, object], ...]).validate_python(body["input"])
    members: Final = (member for tool in tools for member in tool.get("tools") or ())
    calls: Final = (item for item in items if item.get("type") == "function_call")
    return tuple(str(entry["name"]) for entry in (*tools, *members, *calls))


def _call_every_declared_tool(request: httpx.Request) -> httpx.Response:
    if any(map(_name_is_refused, _sent_names(request))):
        error: Final = {"message": "The request contains invalid parameters.", "code": "invalid_request"}
        return httpx.Response(400, json={"error": error})
    body: Final = FIELDS.validate_json(request.content)
    tools: Final = body["tools"]
    assert isinstance(tools, list)
    called: Final = tuple(
        f"{tool['name']}.{tool['tools'][0]['name']}" if tool["type"] == "namespace" else tool["name"] for tool in tools
    )
    output: Final = [{**_call(name, n), "id": f"fc_{n}", "status": "completed"} for n, name in enumerate(called)]
    response: Final = {**_response("muse-ember-1.0"), "output": output, "tools": tools}
    if not body.get("stream"):
        return httpx.Response(200, json=response)
    events: Final = (
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
        *(
            event
            for n, item in enumerate(output)
            for event in (
                {
                    "type": "response.output_item.added",
                    "output_index": n,
                    "item": {**item, "arguments": "", "status": "in_progress"},
                },
                {
                    "type": "response.function_call_arguments.delta",
                    "item_id": item["id"],
                    "output_index": n,
                    "delta": "{}",
                },
                {
                    "type": "response.function_call_arguments.done",
                    "item_id": item["id"],
                    "output_index": n,
                    "arguments": "{}",
                    "name": item["name"],
                },
                {"type": "response.output_item.done", "output_index": n, "item": item},
            )
        ),
        {"type": "response.completed", "response": response},
    )
    return httpx.Response(
        200,
        text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
        headers={"content-type": "text/event-stream"},
    )


@pytest.mark.parametrize("stream", [False, True])
def test_muse_chat_calls_tools_whose_names_it_refuses_under_the_callers_names(
    stream: bool, respx_mock: respx.MockRouter
) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(side_effect=_call_every_declared_tool)
    names: Final = (*_REFUSED_NAMES, "search_tools")
    result: Final = litellm.completion(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[{"role": "user", "content": "find gitlab tools"}],
        tools=[{"type": "function", "function": {"name": name, "parameters": _SCHEMA}} for name in names],
        vertex_project="unit-project",
        stream=stream,
        num_retries=0,
    )
    response: Final = litellm.stream_chunk_builder(list(result)) if stream else result
    assert tuple(call.function.name for call in response.choices[0].message.tool_calls) == names
    sent: Final = _sent_names(route.calls.last.request)
    assert len(frozenset(sent)) == len(names)
    assert sent[-1] == "search_tools"


@pytest.mark.asyncio
async def test_muse_messages_calls_a_tool_whose_name_it_refuses_under_the_callers_name(
    respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True)
    litellm.in_memory_llm_clients_cache.flush_cache()
    respx_mock.post(ENDPOINT).mock(side_effect=_call_every_declared_tool)
    response: Final = await litellm.anthropic_messages(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[{"role": "user", "content": "find gitlab tools"}],
        tools=[{"name": _SEARCH, "input_schema": _SCHEMA}],
        max_tokens=64,
        vertex_project="unit-project",
        num_retries=0,
    )
    assert [block["name"] for block in response["content"] if block["type"] == "tool_use"] == [_SEARCH]


def test_muse_streams_and_echoes_only_the_callers_tool_names(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(side_effect=_call_every_declared_tool)
    tools: Final = [_function(_SEARCH), _docs_namespace(_function("3lookup")) | {"name": "3docs"}]

    def call(stream: bool) -> object:
        return litellm.responses(
            model="vertex_ai/meta/muse-ember-1.0",
            input=[{"role": "user", "content": "find"}],
            tools=tools,
            vertex_project="unit-project",
            stream=stream,
            num_retries=0,
        )

    chunks: Final = tuple(FIELDS.validate_python(chunk.model_dump()) for chunk in call(stream=True))
    sent: Final = _sent_names(route.calls.last.request)
    assert not frozenset(sent) & {_SEARCH, "3lookup", "3docs"}
    assert not any(name in json.dumps(chunks, default=str) for name in sent)
    calls: Final = ((None, _SEARCH), ("3docs", "3lookup"))
    done: Final = _call_names(chunk["item"] for chunk in chunks if chunk["type"] == "response.output_item.done")
    whole: Final = FIELDS.validate_python(call(stream=False).model_dump())
    assert (done, _call_names(whole["output"])) == (calls, calls)
    assert not any(name in json.dumps(whole, default=str) for name in sent)


def test_muse_replays_an_old_call_under_the_name_it_now_declares(respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(side_effect=_call_every_declared_tool)
    called: Final = {"name": _SEARCH, "arguments": '{"query": "gitlab"}'}
    litellm.completion(
        model="vertex_ai/meta/muse-ember-1.0",
        messages=[
            {"role": "user", "content": "find gitlab tools"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call_0", "type": "function", "function": called}],
            },
            {"role": "tool", "tool_call_id": "call_0", "content": "none"},
            {"role": "user", "content": "try again"},
        ],
        tools=[{"type": "function", "function": {"name": _SEARCH, "parameters": _SCHEMA}}],
        vertex_project="unit-project",
        num_retries=0,
    )
    declared, replayed = _sent_names(route.calls.last.request)
    assert declared == replayed


@pytest.mark.parametrize("name", ["search", "_search", "docs.search", "Search-1", "a" * 64])
def test_muse_sends_a_name_it_accepts_unchanged(name: str, respx_mock: respx.MockRouter) -> None:
    route: Final = respx_mock.post(ENDPOINT).mock(side_effect=_call_every_declared_tool)
    litellm.responses(
        model="vertex_ai/meta/muse-ember-1.0",
        input=[{"role": "user", "content": "find"}, _call(name)],
        tools=[_function(name)],
        vertex_project="unit-project",
        num_retries=0,
    )
    assert _sent_names(route.calls.last.request) == (name, name)


def test_muse_does_not_change_the_tools_the_caller_passed(respx_mock: respx.MockRouter) -> None:
    respx_mock.post(ENDPOINT).mock(side_effect=_call_every_declared_tool)
    tools: Final = [_function(_SEARCH)]
    history: Final = [{"role": "user", "content": "find"}, _call(_SEARCH)]
    litellm.responses(
        model="vertex_ai/meta/muse-ember-1.0",
        input=history,
        tools=tools,
        vertex_project="unit-project",
        num_retries=0,
    )
    assert (tools[0]["name"], history[1]["name"]) == (_SEARCH, _SEARCH)
