# Fork patch manifest (delta vs upstream v1.114.2, `v1.114.2..HEAD`)

134 files changed, 6989 insertions(+), 698 deletions(-)

Line numbers are approximate as of the v1.114.2 rollup; for added files `L1-L<n>` is the full file. Roughly 70% of the diff is tests

## Agentic coding clients on the proxy (/v1/messages bridge)

- `litellm/llms/anthropic/messages/adapters/transformation.py` L11, L163, L366-L380: imports for upstream `drop_non_python_regex_patterns` (in `json_schema_utils` since v1.110.0); `_model_supports_web_search_options` gates the web_search -> `web_search_options` reduction to models that map it, since upstream sets it unconditionally and some targets list it as unsupported
- `litellm/llms/anthropic/messages/adapters/transformation.py` L999-L1002, L1013, L1043: keep the Anthropic-only tool keys `allowed_callers` and `input_examples` out of the function parameters (upstream now maps `defer_loading` itself, but still merges other unknown keys into parameters), and sanitize each tool `input_schema` with upstream `drop_non_python_regex_patterns`, which upstream only applies for provider `openai`, so hosted_vllm and Model Garden targets of the bridge need this call
- `litellm/llms/anthropic/messages/adapters/transformation.py` L1269: a web_search tool becomes `web_search_options` only when the model supports it
- `litellm/llms/anthropic/messages/adapters/transformation.py` L1834-L1847, L1853, L1863-L1866: parse each tool call's arguments and drop a call whose arguments are cut off mid-string (upstream's repair only closes brackets and raises there); `_count_openai_tool_calls`
- `litellm/llms/anthropic/messages/adapters/transformation.py` L2009-L2012, L2023-L2026: a dropped tool call maps the stop reason to `max_tokens`
- `litellm/proxy/guardrails/anthropic_sse.py` L19, L55, L448-L457, L469, L472-L473: `_require_parseable_tool_calls` checks the rewritten and source responses before a guardrail rebuilds a stream, so a tool input that is not JSON still fails the rebuild (and a failed stream still gets its upstream error alone) instead of the adapter silently dropping that tool call. Upstream's own guardrail tests fail without it
- `litellm/llms/anthropic/messages/adapters/handler.py` L37, L42-L47, L81, L577-L584: imports, and `_drops_anthropic_tool`
- `litellm/llms/anthropic/messages/adapters/handler.py` L950-L969: strip Anthropic server-side tools (`code_execution`, `web_fetch`, `tool_search_tool`) from the forwarded tools for every target, and the client-executed `bash`, `text_editor` and `memory` tools only when upstream's `is_claude_tool_target` says the target is not Claude; drop a dangling `tool_choice`/`parallel_tool_calls` when no tool is left. This is the only hosted-tool filter on the chat path
- `litellm/llms/anthropic/messages/adapters/handler.py` L1031-L1036: apply model-garden reasoning overrides then GLM classifier overrides before routing
- `litellm/llms/anthropic/messages/native/handler.py` L41, L57, L72, L151-L187: `_declares_responses_endpoint` / `_deployment_supports_responses_api` from model_info, base_model or model cost
- `litellm/llms/anthropic/messages/native/handler.py` L257, L261-L268, L281-L286, L1024: `_should_route_to_responses_api` takes the request `tools` and routes a hosted web search to the Responses API when the deployment serves it (upstream only routes `openai`, prefix-strip cases and xAI there). It keeps upstream's positional signature and its `_BridgeTarget` call site
- `litellm/llms/anthropic/messages/responses_adapters/transformation.py` L9, L37-L41, L64, L66, L77, L489-L503, L1381-L1413, L1427, L1431-L1433, L1437, L1482: hosted web-search helpers (`web_search_call_query`, `_url_citations`) on top of upstream's `_output_item_mapping`; `translate_response` keeps upstream's unified output loop and adds a `web_search_call` branch emitting server_tool_use -> web_search_tool_result, with url citations from the final message attached to the last search result
- `litellm/llms/anthropic/messages/responses_adapters/transformation.py` L1065-L1074, L1079-L1085, L1335: Responses-API `tool_choice` conversion resolves a forced hosted web_search choice to upstream's `_web_search_tool` type using the request tool list
- `litellm/llms/anthropic/messages/responses_adapters/streaming_iterator.py` L22-L25, L33, L40-L45, L52-L53, L188-L189: web-search imports and state on the wrapper
- `litellm/llms/anthropic/messages/responses_adapters/streaming_iterator.py` L284-L327, L413-L416, L529-L531, L610: record search sources from citations; queue `server_tool_use` + paired `web_search_tool_result` blocks, the latter at response completion
- `litellm/llms/anthropic/common_utils.py` L9, L67, L163-L187: `web_search_result_from_source` maps a Responses citation or search source to upstream's `SearchResult`, and `build_anthropic_web_search_tool_result_block` delegates to upstream's `WebSearchTransformation.build_web_search_tool_result_block`. Only the Responses bridge calls them
- `litellm/types/llms/anthropic.py` L899-L922: `is_anthropic_hosted_tool_type` (server-side tools only) and `is_anthropic_client_executed_tool_type`, used by the chat bridge handler (`is_anthropic_web_search_tool` comes from upstream's `adapters/transformation.py`)
- `litellm/llms/anthropic/messages/adapters/streaming_iterator.py` L109, L119-L120, L1038-L1041, L1274-L1277: while a tool_use block is open, skip whitespace-only text chunks. Qwen streams `"\n"` between parallel tool calls before the previous call's closing `}`, which used to open a nameless tool_use that every later Claude turn on that history rejects
- `litellm/llms/anthropic/common_utils.py` L2860-L2946: `repair_nameless_tool_use_blocks_in_anthropic_messages` heals histories already poisoned by that bug. A nameless tool_use is dropped with its tool_result in the next user turn, or renamed `unknown_tool` when dropping would empty either message
- `litellm/llms/anthropic/messages/native/utils.py` L18, L279-L281: `normalize_native_messages` runs the repair after tool_use id normalization. `prepare_native_messages` calls it at both `/v1/messages` entry points before any bridge dispatch, and it also feeds the OpenAI and Vertex count_tokens paths and `convertible_blocks`
- `litellm/llms/openai_like/chat/handler.py` L22-L25, L69, L109: stream via `OpenAIChatCompletionStreamingHandler` over upstream's `aiter_sse_lines`/`iter_sse_lines` splitter so `reasoning_content` deltas and mid-stream errors surface
- `litellm/litellm_core_utils/token_counter.py` L845-L846: `allowed_callers` and `input_examples` count as mapped Anthropic tool keys, because the fork's bridge strips them instead of merging them into the function parameters. Upstream's `test_token_counter_counts_anthropic_tools_as_sent_to_chat_template_families` holds the counter and the bridge to the same shape

## GPT-5.x family enablement

- `litellm/llms/openai/chat/gpt_reasoning_transformation.py` L19, L199, L204, L208: upstream's `_GPT_SERIES_VERSION` unanchored and applied with `search`, so `gpt-<major>.<minor>` is found anywhere in a custom deployment name; `is_model_gpt_5_2/5_4` reuse `_gpt_series_version`. Upstream's alternative is pinning `model_info.mode: responses` per deployment

## Spend accuracy

- `litellm/proxy/hooks/proxy_track_cost_callback.py` L46, L767-L781, L909-L914: `_resolve_failure_log_model` fills model on failed spend logs from `get_model_from_request` route resolver
- `litellm/proxy/auth/auth_exception_handler.py` L26, L36-L39, L198-L228, L288-L290: `_append_requested_model_to_budget_error` appends requested model to BudgetExceededError message. It reads upstream's normalized `request_context`, so a non-object request body cannot crash the auth error path

## Budget controls

- `litellm/proxy/auth/auth_checks.py` L577-L581, L701-L707: a model group whose every deployment sets `model_info.skip_budget_checks: true` counts as budget-free inside upstream's `is_model_cost_zero`, so an over-budget caller is admitted on it while its real price is still billed to spend. Upstream has no equivalent: zero prices would admit the caller but log $0, and per-model budgets cannot cover org, project, tag or global budgets. Because every upstream budget gate asks `is_model_cost_zero`, this one condition reaches the JWT, virtual-key, centralized and custom-auth paths, the guardrail tag-budget path and the router-time fallback budget check without touching any of them. A flagged model that is only reachable through a team-scoped deployment's public name is not found without the team, so those requests are budget-checked as usual (fails closed). A team that has its own unflagged copy of a flagged shared model name is waived too, the same blind spot upstream's zero-cost waiver has
- `litellm/proxy/auth/auth_checks.py` L5019-L5076: `_get_listed_models_from_access_groups` (see Model discovery)

## Vertex Model Garden coding models

- `litellm/litellm_core_utils/prompt_templates/common_utils.py` L1724-L1759: `merge_system_messages_to_front` folds every system message into one leading text-only message. Upstream's `merge_consecutive_system_messages(system_messages_first(...))` is not a substitute: it keeps image parts and empty text in the system content and leaves a `developer` message as a second instruction message, while Vertex MaaS takes one leading system message
- `litellm/llms/vertex_ai/vertex_ai_partner_models/main.py` L13-L16, L266: merge system messages on partner-models dispatch
- `litellm/llms/vertex_ai/vertex_model_garden/main.py` L20, L25-L27, L30, L134-L136: merge system messages on model garden route
- `litellm/llms/vertex_ai/vertex_model_garden/transformation.py` L1-L13: new `VertexAIModelGardenOpenAIConfig`, declares `reasoning_effort` on top of `VertexAILlama3Config`. Upstream reaches the same result when every Model Garden deployment sets `allowed_openai_params: [reasoning_effort]`, so this can go once the deployments carry that
- `litellm/utils.py` L11003-L11008: `ProviderConfigManager` returns model-garden config for `openai/` Vertex prefix, which `get_supported_openai_params` picks up before its own provider branches
- `litellm/utils.py` L6046-L6058: drop `stream_options` in `pre_process_non_default_params` unless `stream is True`; keeps only what upstream's `normalize_responses_api_stream_options` forwards so the Responses bridge contract holds
- `litellm/llms/anthropic/messages/adapters/model_garden_reasoning.py` L1-L91: new, Qwen/GLM family detection; Qwen gets `chat_template_kwargs.enable_thinking: false` and effort mapped to low/medium/xhigh; GLM defaults to `low`, requested tier collapsed to low/high. Both replace a summary-wrapped effort with a plain tier. The family match takes any `vertex_ai` or `hosted_vllm` model whose name contains `qwen` or `glm`, MaaS Qwen included
- `litellm/llms/anthropic/messages/adapters/claude_code_classifier.py` L1-L43: new, detect classifier request by `</block>` stop sequence; floor GLM `max_tokens` at 4096

## Vertex AI decider endpoints (SystemOne decisions provider)

Typed-decision models on Vertex AI dedicated endpoints serve through upstream's decisions API (`POST /v1/systemone`), which validates the request, enforces key and team model access, and prices the answer. The route is keyed on the LiteLLM model group (the `VertexAIModelSet` name), so the serving model can change without gateway changes. A deployment looks like `model: vertex_ai/openai/decider` with `api_base` set to the endpoint's `.../invoke/v1` URL; set `model_info.mode: decisions` so health checks send a decisions request

- `litellm/llms/vertex_ai/decisions/transformation.py` L1-L37: new `VertexAIDecisionsConfig`, upstream's TypeSafe wire format (which the decider container speaks) with no default `api_base` or env fallback, and a Google OAuth token from the deployment's `vertex_credentials`/`vertex_project` as the bearer unless an `api_key` is set. The token source is injectable
- `litellm/utils.py` L10763-L10768, L11330, L11341: `ProviderConfigManager.get_provider_decisions_config` returns it for `LlmProviders.VERTEX_AI` through upstream's provider table, via a lazy-import factory
- `tests/unit/decisions/test_main.py` L2087: `vertex_ai` joins the providers exempt from shipping an `evaluation`-mode cost map row, like `hosted_vllm`, since decider endpoints are self-hosted and have no catalog entry

## Model discovery and access groups

- `litellm/proxy/utils.py` L11065-L11069, L11219-L11223, L11227-L11236, L11249-L11251: team with access groups bounded to `_get_listed_models_from_access_groups`; no fall-through to all proxy models. v1.108.0 split `_get_access_group_models` into an `_AccessGroupModels(team, key)` pair and only adds team-group models to a key whose model check is skipped. v1.114.0 dropped stored `config` as a skip (#57149), so only `all-team-models` remains. The fork keeps its own team rule, so a team whose model list is empty but which has access groups is still restricted to its groups plus the key's groups
- `litellm/proxy/auth/auth_checks.py` L5019-L5076: `_get_listed_models_from_access_groups` reads `listed_model_names` from team/key access groups
- `litellm/proxy/auth/model_checks.py` L302-L307, L320: strip the `no-default-models` sentinel from the granted list
- `litellm/models/access_group.py` L19: `listed_model_names` field on access group table model
- `litellm/types/access_group.py` L11, L25, L47: `listed_model_names` on create/update request and response models. It is required on the response model, which is why upstream dashboard test fixtures carry it
- `litellm/proxy/management_endpoints/access_group_endpoints.py` L600, L690: wire field through create/update handlers
- `litellm/proxy/schema.prisma` L1917, `litellm/schema.prisma` L1917: `listed_model_names String[]` column, identical in all three schema copies (`litellm/proxy-extras/litellm_proxy_extras/schema.prisma` included, upstream CI checks they match)
- `litellm/proxy-extras/litellm_proxy_extras/migrations/20260715120000_add_listed_model_names_to_access_group_table/migration.sql` L1-L3: matching migration
- `litellm/rust/crates/repositories/src/access_group/queries/find_access_group.sql`, `queries.rs`, and the matching `.sqlx/` offline query cache: select `listed_model_names` so upstream's `RustAccessGroupRepository` preserves it on Postgres reads

## Cache invalidation for access groups and team aliases

- `litellm/proxy/auth/auth_checks.py` L4034: `delete_cache_access_object` evicts the access-group cache key locally and broadcasts it through `evict_and_broadcast`, so peer workers drop stale access-group objects instead of only the handling worker (#58362)
- `litellm/proxy/management_endpoints/access_group_endpoints.py` L543-L560, L600, L614-L630, L690, L729-L791: create, update and delete collect affected team aliases and assigned key ids inside the transaction and evict plus broadcast the access-group, team-alias and key cache keys in one batch through `_evict_cached_assignments`; removes the old per-row cache patch helpers (#58362)
- `litellm/proxy/management_helpers/access_group_team_sync.py` L130-L138: `invalidate_access_group_caches` evicts locally and shared, then broadcasts every access-group key in one pipelined batch
- `litellm/proxy/management_helpers/access_group_key_sync.py` L39, L42, L99-L103: moved-group invalidation delegates to `invalidate_access_group_caches`, and `delete_cache_access_object` stays re-exported
- `litellm/proxy/management_endpoints/team_endpoints.py` L3229-L3233: `update_team` evicts and broadcasts the old team-alias cache key when a team is renamed

## Dashboard (litellm/ui/litellm-dashboard)

- `src/app/(dashboard)/access-groups/_components/AccessGroupsModal/AccessGroupBaseForm.tsx`: `listedModelNames` field on access group base form
- `src/app/(dashboard)/access-groups/_components/AccessGroupsModal/AccessGroupEditModal.tsx`: prefill `listedModelNames`; send only when Models tab visited
- `src/app/(dashboard)/access-groups/_components/AccessGroupsDetailsPage.tsx`: Listed Models tab with count badge
- `src/app/(dashboard)/access-groups/_components/AccessGroupsPage.tsx`: map `listed_model_names` into row type
- `src/app/(dashboard)/access-groups/_components/access-group-create/schema.ts`: `listedModelNames` in create schema
- `src/app/(dashboard)/access-groups/_components/access-group-create/mapper.ts`: send `listed_model_names` when non-empty
- `src/app/(dashboard)/access-groups/_components/types.ts`: `listedModelNames` on shared type
- `src/app/(dashboard)/hooks/accessGroups/useEditAccessGroup.ts`: `listed_model_names` on API types
- `src/app/(dashboard)/access-groups/_components/access-group-create/AccessGroupCreateDialog.tsx`: "Models shown in /v1/models" field on the create dialog (hard-coded English where its neighbours use `t(...)`)
- `src/components/add_model/advanced_settings.tsx`: skip-budget-checks switch on add-model advanced settings
- `src/components/add_model/handle_add_model_submit.tsx`: map `skip_budget_checks` into `model_info`
- `src/components/ModelInfoEditForm.tsx`: skip-budget-checks field in edit form and read-only display
- `src/components/model-edit/mapper.ts` L59, `src/components/model-edit/schema.ts` L63: map and validate `skip_budget_checks` in the model edit form
- `src/components/model_info_view.tsx`: persist `skip_budget_checks` in model_info update

## Tests

- `tests/unit/proxy/auth/test_user_api_key_auth.py` L948-L1066: requested model appended to budget errors (`_append_requested_model_to_budget_error`)
- `tests/unit/proxy/auth/test_user_api_key_auth_deployment_profile.py` L325: upstream's JWT end-user budget refusal test expects the requested model appended to the budget error message
- `tests/unit/litellm_core_utils/prompt_templates/test_litellm_core_utils_prompt_templates_common_utils.py` L28, L1578-L1608: system message merging
- `tests/unit/llms/anthropic/messages/adapters/test_anthropic_messages_adapters_transformation.py` L1651-L1703: truncated tool calls dropped, intact ones kept; L5369: `input_examples` kept out of the forwarded parameters; L7168-L7231: Anthropic-only tool params kept out of the forwarded schema
- `tests/unit/llms/anthropic/messages/adapters/test_claude_code_classifier.py` L1-L73: classifier detection and max_tokens floor
- `tests/unit/llms/anthropic/messages/adapters/test_claude_code_request_shapes.py` L1-L178: stage-1/stage-2/probe/main-loop/artifact request shapes over fixtures
- `tests/unit/llms/anthropic/messages/adapters/test_handler_hosted_tool_stripping.py` L1-L217: server-side tool stripping, client-executed tools kept on Claude targets, dangling tool_choice
- `tests/unit/llms/anthropic/messages/adapters/test_handler_output_config_passthrough.py` L68, L72, L224-L326, L481-L562: `TestQwenGlmThinkingDisable` and `TestGlmClassifierMaxTokensFloor`
- `tests/unit/llms/anthropic/messages/adapters/test_model_garden_reasoning.py` L1-L148: Qwen/GLM reasoning defaults and tier mapping
- `tests/unit/llms/anthropic/messages/adapters/test_streaming_iterator_tool_args.py` L719-L816: whitespace text between parallel tool call arguments keeps the tool_use block whole
- `tests/unit/llms/anthropic/messages/native/test_anthropic_messages_handler.py` L435-L520: nameless tool_use healing before dispatch; L1397, L1565-L1710: responses-endpoint routing gate
- `tests/unit/llms/anthropic/messages/responses_adapters/test_responses_adapters_streaming_iterator.py` L1654-L1869: streaming web-search block emission
- `tests/unit/llms/anthropic/messages/responses_adapters/test_responses_adapters_transformation.py` L3670-L3834: web_search tool_choice and response translation
- `tests/unit/llms/anthropic/test_anthropic_common_utils.py` L5381-L5589: nameless tool_use repair
- `tests/unit/llms/openai/test_is_model_gpt_5_model.py` L251-L272: gpt-5.x version detection anywhere in custom deployment names
- `tests/unit/llms/openai_like/chat/test_openai_like_handler.py` L1-L124: reasoning passthrough streaming
- `tests/unit/llms/openai_like/chat/test_openai_like_chat_handler.py` L95, L115-L116: upstream's unicode line separator test reads the delta from the fork's `ModelResponseStream` chunks instead of the Databricks iterator's `text` field
- `tests/unit/test_groq_streaming_encoding.py` L18, L37-L41, L59, L69: upstream's UTF-8 streaming test reads the deltas from the fork's `ModelResponseStream` chunks, like the line separator test above
- `tests/unit/proxy/spend_tracking/native_budgets_golden/native_budgets_proxy_path.json`: the recorded Python refusals carry the fork's ` Requested model: <model>` suffix (and the matching `content-length`), the only difference from upstream's recording. `record_native_budgets.py --check` passes
- `tests/unit/llms/vertex_ai/decisions/test_transformation.py` L1-L101: decider calls the dedicated endpoint with a Google OAuth token from a service-account key, prefers a configured `api_key`, rejects a missing `api_base` (plus an empty `__init__.py`)
- `tests/unit/llms/vertex_ai/test_vertex_system_message_merge.py` L1-L108: system message merging
- `tests/unit/llms/vertex_ai/vertex_model_garden/test_vertex_model_garden_transformation.py` L1-L47: reasoning_effort declaration and config resolution (plus an empty `__init__.py`)
- `tests/unit/proxy/auth/test_auth_checks_object_access_and_lookup.py` L13354-L13403: listed-models resolution from access groups
- `tests/unit/proxy/auth/test_auth_exception_handler.py` L1316-L1317: upstream's spend-logs metadata test expects the requested model appended to the budget error message
- `tests/unit/proxy/auth/test_custom_auth_end_user_budget.py` L587-L628: custom-auth path honors budget-exempt models through upstream's own code
- `tests/unit/proxy/auth/test_fallback_budget.py` L8, L363-L389: exempt paid fallback target allowed for an over-budget key, through a `Router` and through the `RoutingContext` the router passes
- `tests/unit/proxy/auth/test_model_budget_exempt.py` L1-L131: only a fully flagged group counts as budget-free (alias, string `"true"`, mixed group and unmapped cases), the flag toggles both ways through `upsert_deployment`, and an over-budget user is admitted on the flagged model and refused on a paid one through `common_checks`
- `tests/unit/proxy/auth/test_model_checks.py` L3137-L3158: sentinel strip with access-group models
- `tests/unit/proxy/hooks/test_proxy_track_cost_callback.py` L3428-L3490: failure log model resolution
- `tests/unit/proxy/management_endpoints/test_access_group_endpoints.py` L41, L59, L107, L127, L259, L263-L277: listed_model_names in create/update payloads
- `tests/unit/proxy/auth/test_auth_checks.py` L1626-L1649, `tests/unit/proxy/management_endpoints/test_access_group_endpoints.py` L822-L894, `tests/unit/proxy/management_endpoints/test_key_management_endpoints.py` L21669, L21699, L21801, L21868, L21914, L21981, L22057, L22121, L22208, `tests/unit/proxy/management_endpoints/test_team_endpoints.py` L12343-L12392, L17078-L17222, `tests/unit/proxy/management_helpers/test_access_group_team_sync.py` L14-L40, `tests/integration/management/test_team_update_multi_instance.py` L218-L276: #58362 access-group and team-alias cache eviction reaches peer workers and batches broadcasts
- `tests/unit/proxy/utils/helpers/test_model_access.py` L380-L432: access-group listed-models bounding
- `tests/unit/test_utils.py` L13657-L13704: stream_options drop unless streaming
- Fixtures: `tests/unit/llms/anthropic/messages/adapters/fixtures/claude_code_2_1_266/`: recorded Claude Code 2.1.266 payloads, with empty `__init__.py` files in both fixture directories since upstream's `test_package_layout.py` requires every directory under `tests/unit` to be a package (main_loop, main_loop_title_no_thinking, probe_stage1_sonnet5, stage1, stage2, tool_search_stage1, tool_search_stage2)
- Dashboard fixtures: `AccessGroupsPage.integration.test.tsx`, `AccessGroupEditModal.integration.test.tsx`, `useAccessGroups.test.ts`, `AccessGroupsDetailsPage.integration.test.tsx`, `AccessGroupCreateDialog.integration.test.tsx`, `mapper.test.ts`, and `model_info_view.integration.test.tsx` (which also carries `skip_budget_checks` and tells the two switches apart): upstream fixtures carry the fork's required `listed_model_names`

`test_handler_hosted_tool_stripping.py::test_web_search_options_still_set_for_models_that_map_it` registers its own web-search-capable Gemini entry, since v1.104.0's map no longer flags `gemini/gemini-2.0-flash`


## Vertex Muse reasoning replay

- `litellm/llms/vertex_ai/responses/transformation.py` L18, L97-L115, L398: Vertex Muse answers 400 `invalid_reasoning_replay` to any replayed reasoning item that has readable text or no `encrypted_content`, so a session that falls back or switches to Muse breaks on every turn. `_muse_input` drops reasoning Muse cannot read and sends Muse's own items as `encrypted_content` only. Messages, tool calls and tool results are untouched
- `litellm/litellm_core_utils/prompt_templates/reasoning_utils.py` L114-L125, L139: `invalid_reasoning_replay` counts as a rejected-reasoning code next to `invalid_encrypted_content`, so upstream's resend without encrypted reasoning also covers a blob another provider minted
- `tests/unit/llms/vertex_ai/responses/test_vertex_muse_responses_transformation.py` L876-L1016: replayed item shapes, the single resend, and a router fallback to Muse over `/v1/responses`, chat completions and `/v1/messages`


## Vertex Muse tool names

- `litellm/llms/vertex_ai/responses/tool_names.py` L1-L116: new. Vertex Muse answers 400 to a tool name over 64 characters or one with a dot-separated part that does not start with a letter, which breaks clients that prefix MCP tools with a UUID. `muse_tool_name` rewrites only refused names, with a hash of the original so the same name maps the same way on every turn, and `with_original_names` restores the caller's names in responses and stream events
- `litellm/llms/vertex_ai/responses/transformation.py`: `_muse_input` and `transform_responses_api_request` rename replayed calls and declared tools, and both response transforms restore them
- `tests/unit/llms/vertex_ai/responses/test_vertex_muse_responses_transformation.py` L1018-L1220: refused, accepted and replayed names over chat completions, `/v1/responses` and `/v1/messages`, streaming included


## Vertex AI context caching

- `litellm/llms/vertex_ai/context_caching/vertex_ai_context_caching.py` L37, L114-L141, L704-L713, L890: when the `cachedContents` creation call fails with a 400, which Google answers for a model without explicit caching support (`gemini-4-argon`: "does not support explicit context caching") or content below the cache minimum, `_warn_cache_creation_rejected` logs a warning and the request goes out uncached with the original messages and `tools`/`tool_choice`. Every other status (401, 403, 429, 5xx) raises `VertexAIError` as upstream does. The sync path restores the tools it already popped. The async path raises `_CachedContentsCreationRejectedError` out of upstream's single-flight `lookup_or_create`; it subclasses upstream's `_CachedContentsNotServedError`, so upstream's own 404 skip degrades it before the tools are popped. A 400 that names a rejected thought signature still raises, so upstream's signature retry resends the history inline with its placeholder signature in one request (upstream's `test_rejected_thought_signature_retry.py` holds this). Claude Code always sends `cache_control`, so raising on the 400 failed every request for those models. Upstream still raises as of v1.114.2
- `tests/unit/llms/vertex_ai/context_caching/test_vertex_ai_context_caching.py` L480, L490, L493-L499, L506-L507, L522-L558, L560, L808-L887: the sync and async 400 tests assert the degrade contract (full prompt returned, tools restored, no cache name), and 401, 403, 429 and 503 still raise on the sync path; timeout tests keep raising 408
- `tests/unit/llms/vertex_ai/context_caching/test_known_cached_contents.py` L349-L361: an async 400 for the model degrades to an uncached request, next to upstream's restored `test_async_create_http_error_surfaces_its_status_code`


## Build, ops and misc

- `.github/workflows/fork-docker-build.yml` L1-L93: fork image build from upstream's `litellm/deploy/docker/Dockerfile`, datetime-stamped tags
- `.github/workflows/{auto-close-duplicates,codeql,create-rc-branch,e2e_record_replay,image-scan,interactions-spec-canary,osv-scan,scorecard,stale,test-integration,test-mcp-dependency-resolution,test-rust}.yml`: cron `schedule` triggers removed so nothing runs on a timer in the fork
- `litellm/ui/litellm-dashboard/src/lib/http/schema.d.ts`: generated API schema types (`listed_model_names` plus the upstream #58990 refresh)
- `litellm/proxy/_lazy_openapi_snapshot.json`: generated OpenAPI snapshot (`listed_model_names` plus the upstream #58990 refresh)

## Absorbed by upstream (no longer carried)

Every drop below was verified by reverting the patch and rerunning its tests or an end-to-end probe

### v1.114.2

Nothing absorbed. v1.114.2 stacks on v1.114.1 from `stable/1.114.x`, so no v1.114.1 fixes are missing, and it changes 43 files. The only file it shares with the fork is `tests/unit/test_utils.py`, where upstream adds the `gemini_*` cost map schema rows above the fork's appended `stream_options` tests, which moved down 7 lines. The release also gates spend reconciliation and prompt cache alerts behind `LITELLM_ENABLE_EXPERIMENTAL_SPEND_RECONCILIATION` and `LITELLM_ENABLE_EXPERIMENTAL_PROMPT_CACHE_ALERTS`, reads Gemini behavior from `gemini_` cost map flags, adds the SCIM `attribute_mapping.userName: user_id` option, and restores per-model limits on customer creation. Regenerating the lazy OpenAPI snapshot and dashboard API types produced no drift.

### v1.114.1

Nothing absorbed. v1.114.1 stacks on v1.114.0 from `stable/1.114.x` and touches ten files the fork patches: the Anthropic messages and Responses streaming iterators and adapter transformation gain Fireworks FireRouter response-header propagation, `proxy_track_cost_callback.py` and `proxy/utils.py` gain the custom-guardrail failure-billing provenance and SpendLog column conformance, and the lazy OpenAPI snapshot and dashboard API types gain the `full_request_metadata`, `bill_all_guardrail_entries_on_failure`, `parse_request_body_like_route`, `team_guardrails_*` and guardrail `team_id` fields. The release also carries the MCP OAuth URL validation and no-redirect changes, custom-code guardrail plain-value metadata, request body parsing fixes and spend-log fixes. Only the appended tests in `tests/unit/llms/anthropic/messages/responses_adapters/test_responses_adapters_streaming_iterator.py` conflicted, resolved by keeping upstream's FireRouter test beside the fork's web-search streaming tests. Regenerating the lazy OpenAPI snapshot and dashboard API types produced no drift.

### v1.114.0

Nothing absorbed. v1.114.0 is cut from main and changes files beside the fork hunks, including Anthropic effort defaults (#55707), guardrail SSE stream rebuilds (#56133), key and personal-key model checks and model listing (#57149, #57447, #56069), schema migrations and Rust query caches; the fork keeps every patch. Four textual conflicts were resolved by keeping upstream's changes alongside the fork hunks: `litellm/llms/anthropic/messages/responses_adapters/transformation.py`, `litellm/proxy/guardrails/anthropic_sse.py` and the appended tests in `tests/unit/proxy/auth/test_model_checks.py` and `tests/unit/test_utils.py`. Upstream's lazy OpenAPI snapshot and dashboard API types were stale after #58931; regenerating them applies the same refresh as upstream #58990 and the source description update for `use_spend_logs_ledger`.

Stable-only backports present in v1.113.5 that v1.114.0 lacks, matched by PR number: #50875, #54422, #54429, #54813, #55316, #57357, #57553, #57977, #58019, #58028, #58119, #58120, #58231, plus the stable equivalents of shipped main fixes #57608 (covered by #57614) and #57901 (covered by #57948), and the stable test-only backports #55291, #55409, #55560, #55638, #56435. PR #58362 is not in v1.114.0 because it merged to main after the release cut, so the fork keeps it as a cherry-picked commit.

### v1.113.5

Nothing absorbed. v1.113.3 through v1.113.5 stack on v1.113.0 from `stable/1.113.x` and touch no file the fork keeps patched except the generated dashboard schema types and `test-rust.yml`, where the fork's `listed_model_names` types and stripped cron trigger are unchanged. The release carries spend-ledger default and queue changes, Azure Redis workload identity, `silent_model` mirroring, PgBouncer virtual-key fixes, FIPS provider work and Rust database pool timeouts.

Dropped rather than absorbed: the `muse-ember-1.1` catalog patch (`model_prices_and_context_window.json`, `litellm/model_prices_and_context_window_backup.json`, the `ModelInfo.default_reasoning_effort` `"max"` type change and its test). Pricing data is never forked and v1.113.5 ships no `vertex_ai/meta/muse-ember-1.1` row, so the fork delta strips back to upstream's catalogs.

### v1.113.2

Nothing absorbed. Both v1.113.1 and v1.113.2 stack on v1.113.0 from `stable/1.113.x` (24 files changed, covering Fireworks router spend logs, precompiled Docker Python bytecode, the OTel server span under ddtrace-run, AWS refetched credentials, `/v1/messages` retry and fallback pricing, delegated managed-agent RBAC, and blocked URL allowlist guidance) and touch no file the fork patches. The rollup was rebased straight onto v1.113.2 with no conflicts and an identical fork delta.

### v1.113.0

Absorbed or simplified by the release:

- `litellm/llms/anthropic/messages/adapters/tool_search.py`, `tests/unit/llms/anthropic/messages/adapters/test_tool_search.py`, the `emulate_tool_search`, `forwards_tool`, `expand_tool_references` and `tool_catalog` hunks in `litellm/llms/anthropic/messages/adapters/transformation.py`, and the corresponding tool-search expansion tests in `test_anthropic_messages_adapters_transformation.py` and `test_claude_code_request_shapes.py`: upstream PR #54183 added per-deployment `model_info.deferred_tools` (`drop`, `passthrough`, `native`, and `emulate` via `deferred_tool_emulation.py` with a `CallLoadedTool` dispatcher). The fork's unconditional deferred-tool filter and `<functions>` expansion overrode upstream's `drop` and `passthrough` modes and failed 9 of upstream's new `deferred_tools` tests. Behavioral shift to note for operators: upstream defaults to `drop` (sending deferred tools upfront as plain functions) instead of unconditional emulation, and deployments that want emulation now set `model_info.deferred_tools: emulate` (or `native` on OpenAI/Azure)
- `"defer_loading"` in `litellm/litellm_core_utils/token_counter.py` and `litellm/llms/anthropic/messages/adapters/transformation.py`: upstream #54183 now maps `defer_loading` itself in both places, so the fork keeps only `allowed_callers` and `input_examples`
- `web_search` tool translation in `litellm/llms/anthropic/messages/responses_adapters/transformation.py`: upstream added `_is_web_search_tool` and `_web_search_tool` for `translate_tools_to_responses_api`, so the fork keeps only the `translate_tool_choice_to_responses_api` lookup and the `web_search_call` response and citation translation

This release carries 682 upstream PRs since v1.112.0. Upstream added `.github/workflows/test-mcp-dependency-resolution.yml` with a `schedule:` trigger, which is stripped like the other scheduled workflows. Upstream split the dashboard model edit form into `model-edit/mapper.ts` and `model-edit/schema.ts`, so `skip_budget_checks` now wires through those files alongside `ModelInfoEditForm.tsx`. Upstream's new `tests/unit/proxy/auth/test_user_api_key_auth_deployment_profile.py` asserts the exact `BudgetExceededError` message string, so it carries the fork's ` Requested model: model-a` suffix like `test_auth_exception_handler.py`. Vertex AI explicit context caching still raises on 400 in v1.113.0, so that fallback stays.

### v1.112.0

Absorbed or simplified by the release:

- `is_anthropic_web_search_tool` in `litellm/types/llms/anthropic.py`: upstream added the same `is_anthropic_web_search_tool` helper in `litellm/llms/anthropic/messages/adapters/transformation.py` (#53376), so the fork's duplicate is dropped and both callers (`native/handler.py` and `responses_adapters/transformation.py`) import upstream's helper
- `as_responses_item_mapping` and the duplicate dict branch in `litellm/llms/anthropic/messages/responses_adapters/transformation.py`: upstream added `_output_item_mapping` and unified `translate_response` into one loop (#52116), so the fork drops `as_responses_item_mapping` and uses upstream's `_output_item_mapping` in both `transformation.py` and `streaming_iterator.py`
- `.github/workflows/codeql.yml` and `.github/workflows/image-scan.yml`: upstream removed their `pull_request` triggers, so the fork takes upstream's `workflow_dispatch:` and strips only `schedule:`

This release carries 830 upstream commits since v1.111.0. Upstream moved `AccessGroupRepository.find_by_access_group_id` onto a Rust sqlx repository (`litellm/rust/crates/repositories/src/access_group/`), so `listed_model_names` was added to `find_access_group.sql`, `AccessGroup`, and its `.sqlx/` offline query descriptor (`SQLX_OFFLINE=true cargo check -p litellm-repositories` passes). Upstream's `test-rust.yml` gained a `schedule:` trigger, which is stripped like the other scheduled workflows. Vertex AI explicit context caching still raises on 400 in v1.112.0, so that fallback stays

Hand merges: `litellm/utils.py` keeps upstream's new `litellm_proxy` decisions provider beside `vertex_ai`. `vertex_ai_context_caching.py`, `vertex_model_garden/main.py`, `proxy_track_cost_callback.py`, `adapters/handler.py`, `adapters/transformation.py`, `native/handler.py`, and `responses_adapters/streaming_iterator.py` were adjacent import, loop, or helper merges. Test follow-ups updated `test_custom_auth_end_user_budget.py` for upstream's renamed `check_key_model_budget_with_fallback`, updated `test_user_api_key_auth.py` for typed `AuthObject` cache keys and `prisma_with_empty_config()`, and re-recorded `native_budgets_proxy_path.json` (`record_native_budgets.py --check` passes)

### v1.111.0

Absorbed by the release:

- the budget fallback reachability gate, the team alias resolution in the budget skip, and the `team_id` / `team_model_aliases` threading through `request_skips_budget_checks`, `user_api_key_auth.py` and `fallback_budget.py`: the fork now takes upstream's behavior here to keep the patch small. Upstream's `budget_served_model` resolves aliases the way dispatch does, and its router-time fallback check refuses a paid fallback for an over-budget key or user (not team, org or end-user budgets, and without a reservation). A zero-cost or flagged model with a paid fallback therefore waives auth-time budgets again, as upstream intends. The exemption itself moved into `is_model_cost_zero` (see Budget controls), so `user_api_key_auth.py` and `fallback_budget.py` match upstream byte for byte
- `model_prices_and_context_window.json`, `litellm/model_prices_and_context_window_backup.json`, and the two carbon tests in `tests/unit/test_model_prices_and_context_window.py`: v1.111.0 ships the `gemini-4-carbon` rows (plus more providers' copies) and its own carbon tests, so the Gemini 4 Carbon backport is dropped whole and the price maps match upstream again
- the model leaderboard alias merge (`model-insights/_components/modelInsightsData.ts`, `ModelInsightsView.tsx` and their tests): upstream deleted the leaderboard page and folded it into Usage (#51426), so the patch went with the files. Usage does not rank by underlying model, so the fork no longer collapses aliases anywhere in the dashboard

This is a jump from `stable/1.110.x` to a tag cut from main (638 upstream commits since the shared base). Upstream moved `ui/` to `litellm/ui/`, `litellm-proxy-extras/` to `litellm/proxy-extras/`, the root `schema.prisma` to `litellm/schema.prisma` and the root `Dockerfile` to `litellm/deploy/docker/Dockerfile`, and deleted `docs/`. The fork's dashboard patches, its access-group migration and `fork-docker-build.yml` follow the new paths. Upstream's one new workflow, `root-entry-limit.yml`, has no cron

Hand merges: the decisions provider table keeps upstream's new `vercel_ai_gateway` beside the fork's `vertex_ai`. Vertex partner models keep upstream's new request label imports beside the fork's merge import. `image-scan.yml` keeps upstream's new `.github/grype.yaml` path and still drops the cron. The rest were imports and tests both sides appended at the end of a file

Upstream changes that needed fork follow-ups: Upstream's new Vertex thought-signature retry expects a cache-creation 400 naming a rejected signature to raise, so the fork's cache-creation degrade now skips that case (without it the retry still succeeded but cost an extra generate call). Upstream's new Groq UTF-8 test, its native-budget golden recordings and its package layout check needed the test-side follow-ups listed under Tests

`tests/unit/test_utils.py::test_oidc_google_api_key_fails_closed_when_the_metadata_server_fails_and_recovers_on_the_next_call[disconnected-async]` still fails in this sandbox when run alongside other tests and passes alone, so it stays an environment issue

### v1.110.3

Nothing absorbed. The 14 commits between v1.110.2 and v1.110.3 (audit log rows stored before #50929 read and decoded before masking, Gemini pass-through file ownership on get and delete, MCP gateway DCR client registration made opt-in, the router reroute fallback fix in `litellm-rust`, and version bumps) touch no file the fork patches. The rollup was rebased straight onto v1.110.3 with no conflicts and the fork delta is byte-identical against the old base. The `_types.py` change is a masking refactor inside `LiteLLM_AuditLogs` with no new request or response fields

### Fork cleanup on v1.110.2

A review of every patch against v1.110.2 removed or reshaped these. Each drop was checked by restoring upstream's code and rerunning the fork's and upstream's tests

- `/decider` pass-through (`litellm/llms/vertex_ai/passthrough/`, the route in `llm_passthrough_endpoints.py`, its `_lazy_features.py` and `_types.py` entries, `test_decider_pass_through_endpoints.py`): replaced by the `vertex_ai` decisions provider on upstream's `/v1/systemone`. The route relayed any path to any router group, and a model named only in `?model=` skipped the key's model access check. The `/v1/evaluate`, `/v1/sessions` and `/health` relays went with it
- `litellm/llms/azure/chat/gpt_reasoning_transformation.py` and its tests: upstream already turns the 400 a tiny `max_completion_tokens` gets into an empty `finish_reason: "length"` response (`azure.py`, `openai/common_utils.py`)
- `tests/unit/llms/bedrock_mantle/chat/test_bedrock_mantle_transformation.py`: upstream's own Mantle tests cover the gpt-5.6/gpt-6 `max_completion_tokens` mapping
- `litellm/integrations/shadow_eval_logger.py`: upstream's check matches the typed `web_search_20250305` tool every recorded Claude Code request uses
- `litellm/litellm_core_utils/prompt_templates/factory.py` and its test: both `/v1/messages` entry points repair nameless tool_use blocks before any bridge dispatch, and OpenAI-format clients never produce them
- `AnthropicWebSearchResult`, `AnthropicWebSearchResultBlock` and the builder body: the Responses bridge builds the block with upstream's `WebSearchTransformation` from upstream's `SearchResult`
- the tools-first reorder in the adapter, the `dict.fromkeys` wrappers in `proxy/utils.py`, the fork's rewrite of upstream's two tool_reference tests, three `test_model_checks.py` tests and the headroom stream_options test: upstream already covers each one

Reshaped rather than dropped: the budget exemption now reads the router only through `registry()` and `settings()` and lives inside upstream's `request_skips_budget_checks` (upstream's router surface and recursion CI checks pass again, and the router-time fallback check works with the `RoutingContext` it really gets), the chat bridge keeps `bash`, `text_editor` and `memory` for Claude targets, and the context-caching fallback applies only to a 400

### v1.110.1 and v1.110.2

Nothing absorbed. Both patch releases stack on v1.110.0 from `stable/1.110.x`, so the fork rollup was rebased straight onto v1.110.2 with no conflicts. They mostly fix the Responses bridge (system prompts sent as input messages so GPT-6.2 caches them, stored-chain lookups, no stream restarts once output reached the client), plus `/key/info` ownership checks, JWT issuer mapping, Claude `temperature=1`, forwarded-credential pricing and a Rust router memory leak. Only `responses_adapters/transformation.py` and its test file overlap the fork, and the fork's web search hunks there moved down 9 and 42 lines unchanged

### v1.110.0

Absorbed by the release:

- `litellm/proxy/management_endpoints/key_management_endpoints.py` and its two `info_key_fn` tests in `test_key_management_endpoints.py`: upstream now returns 400 from `/key/info` when neither `?key=` nor an authenticated virtual key is present (`test_info_key_fn_no_key_returns_400_not_500`), and its `not key` check also catches an empty string, so the file and its tests match upstream again
- `.github/workflows/weekly_load_anomaly.yml`: upstream deleted the workflow, so the fork's cron strip went with it

Every other fork patch was rechecked by restoring upstream's v1.110.0 copy of each fork-modified file in `litellm/` one at a time and rerunning the fork's tests. Each restore failed a fork test or an upstream test the fork keeps green (`test_token_counter.py` for the tool-key set, `tests/unit/proxy/guardrails` for `anthropic_sse.py`), except `shadow_eval_logger.py`, which no test covers and which still matters because upstream's web search check misses the bare hosted `web_search` tool. `_lazy_features.py` and `_types.py` have no test either, and upstream has no `/decider` route. The `gemini-4-carbon` rows are still not in upstream's cost map, so that backport stays

Hand merges: upstream moved `drop_non_python_regex_patterns` into `json_schema_utils` and split tool result handling into `_tool_message`, which now carries `tool_catalog` too. Upstream translates tools after metadata and tool choice, and the fork still translates them first so tool_reference expansion has a catalog, then passes the catalog into upstream's later message translation, which now takes a `ChatRouteInputs` route. `native/handler.py` was rebuilt from upstream's copy (new `_BridgeTarget` call site) with the fork's web search routing added as an optional `tools` argument. The two price maps keep upstream's new `bedrock_mantle/gpt-terra-latest` alias beside the fork's `gemini-4-carbon` rows, and `osv-scan.yml` again keeps upstream's branches but not the cron. The fork's history was squashed into one rollup commit on v1.110.0, like the v1.103.0 rollup, because the first fork commit conflicted with code later fork commits rewrote

`tests/unit/test_utils.py::test_oidc_google_api_key_fails_closed_when_the_metadata_server_fails_and_recovers_on_the_next_call` fails in this sandbox on a clean v1.110.0 checkout as well, so it is an upstream or environment issue, not a fork regression

### v1.109.1

Absorbed by the release:

- `litellm/litellm_core_utils/streaming_handler.py`: upstream guards choice-less chunks on all three accumulation paths and moved the accumulation into `_accumulate_streamed_delta`, so the fork's guard is gone
- `model_prices_and_context_window.json`, `litellm/model_prices_and_context_window_backup.json`, `model_prices_and_context_window.schema.json`: v1.109.1 ships all six gpt-6.1-terra rows (its base `gpt-6.1-terra` row is newer than the fork's copy) and deleted the schema file, so the terra backport is dropped whole
- `litellm/proxy/anthropic_endpoints/gateway_endpoints.py`, `litellm/proxy/_types.py`, `tests/unit/proxy/anthropic_endpoints/test_gateway_endpoints.py`, `tests/unit/proxy/auth/test_route_checks.py`: upstream mounts `model_list` at `GET /claude_code_gateway/v1/models` behind the gateway flag, lists it in `MODEL_LIST_ROUTES` and tests discovery, auth and the disabled gateway itself. The fork's route, its `anthropic_routes` entry and its tests are dropped
- `litellm/types/llms/anthropic.py`: upstream added its own `AnthropicResponseContentBlockServerToolUse` and `AnthropicResponseContentBlockWebSearchToolResult`. They were defined after the fork's copies and shadowed them, so the fork's copies are gone and fork callers build upstream's models
- `litellm-rust/crates/llms-types/src/providers/anthropic/beta.rs`: the Databricks beta patch and its v1.108.0 revert both drop out, leaving upstream's file untouched

This is a jump from the `lts/1.108.x` line to a tag cut from main, so it carries everything main gained since 1.108 branched, including the move of `litellm/llms/anthropic/pass_through/` to `litellm/llms/anthropic/messages/` (with `pass_through/messages/` becoming `messages/native/`). Fork files and imports follow the new paths, and the old package stays importable through upstream's shim. Upstream also renamed `gpt_5_transformation.py` to `gpt_reasoning_transformation.py` for OpenAI and Azure, moved the Vertex partner `llama3` config to `llama`, and switched the openai_like stream to an SSE line splitter

Some v1.108.x behavior was LTS-only and is not on main at v1.109.1, so it is gone with the base rather than dropped by the fork. The bridge no longer keeps encrypted reasoning for requests that end in the Responses API (`ChatRouteInputs` and `openai_thinking_routes_to_responses` do not exist on main), and the chat bridge no longer answers 400 for `mcp_servers` a translated route cannot run. The fork's merged `translate_anthropic_to_openai` therefore follows main: it builds the request, converts tools first for the tool_reference catalog, then converts messages with the fork's `tool_catalog`, then metadata, tool choice and thinking. LTS-only tests that rode along in conflict blocks (the MCP server tests in `test_handler_output_config_passthrough.py`, the `acompact_responses` assert in `test_utils.py`) were removed, and the gpt-6.1-terra `INTENDED_SCHEMA` test hunk went with upstream's inline schema

Hand merges: `_should_route_to_responses_api` takes the fork's `model`/`tools`/`model_info` plus upstream's new `stop_sequences` veto, and passes `model_info` into upstream's 4-argument `_responses_mode_is_lost_by_prefix_strip`. `_should_skip_budget_checks` keeps upstream's route skip ahead of the MCP discovery skip. Vertex partner models apply upstream's `messages_with_file_parts_as_image_urls` before the fork's system message merge. The dashboard skip-budget-checks switch sits after upstream's new Kubernetes pod discovery switch, and the edit form's zod shape already carried it. The lazy OpenAPI snapshot and dashboard API types regenerate unchanged

### v1.108.4

Absorbed by the releases (v1.108.2 through v1.108.4 stack on v1.108.1 from `lts/1.108.x`, so the fork commits were rebased straight onto v1.108.4):

- `.github/workflows/{auto_update_price_and_context_window,sync-together-ai-models,weekly_load_anomaly}.yml`: the fork only stripped their cron triggers. Upstream deleted all three workflows (#48473, #49722), so the fork hunks went with them

Nothing else was absorbed. The releases mostly carry Anthropic `/v1/messages` bridge fixes for encrypted reasoning (keep it on tool turns, retry once without it when a backend cannot decrypt it, stop SDK retries resending a rejected block), MCP server handling on translated routes (#48931), Bedrock structured output, service tier and pass-through guardrail fixes, a router wildcard fix for team deployments and a filelock and oauthlib bump. Upstream's `translate_anthropic_to_openai` now converts messages after tools and thinking so the route can decide whether encrypted reasoning survives, and passes `api_base` and `reasoning_summary` through. The fork keeps converting tools first (tool_reference expansion needs the translated catalog), so the merged method runs tools, metadata, tool choice, thinking, then messages with both upstream's `route` and the fork's `tool_catalog`. `create-rc-branch.yml` keeps dropping upstream's new Monday cron. The other conflicts were imports and tests both sides appended at the same spot, and `messages/handler.py` keeps upstream's new `may_name_litellm_mcp_gateway` import while still dropping `AllAnthropicToolsValues`. The gpt-6.1-terra price rows are still not upstream, and the lazy OpenAPI snapshot and dashboard API types regenerate unchanged

### v1.108.1

Nothing absorbed. The patch release stacks on v1.108.0 from `lts/1.108.x` and backports router cooldown fixes for string fallback targets, aiohttp session lifetime fixes, Bedrock guardrail and claude_platform pricing, Gemini audio tier pricing, a Vertex tier price sync, Postgres timeouts on spend reads, team-deployment skipping for pass-through credentials and `custom_provider_map` video providers. It touches `litellm/utils.py`, `litellm/proxy/utils.py`, `litellm/types/llms/anthropic.py`, `tests/unit/test_utils.py` and both price JSONs beside the fork's hunks, which only moved down. Two hunks needed hand merging. The gpt-6.1-terra rows were re-appended onto v1.108.1's price maps, and `osv-scan.yml` keeps upstream's new `rc/**`, `stable/**` and `lts/**` pull request branches while still dropping its cron. The lazy OpenAPI snapshot and dashboard API types regenerate unchanged

### v1.108.0

Absorbed by the release:

- `litellm/llms/bedrock_mantle/chat/transformation.py`: the gpt-5.6/gpt-6 `max_completion_tokens` change (#43982) ships upstream, so the fork's copy is gone. Its unit tests stay, since upstream has none for it
- `litellm-rust/crates/llms-types/src/providers/anthropic/beta.rs`: v1.108.0 marks `dangerous-tool-use-2026-09-03` unsupported for Databricks in both `anthropic_beta_headers_config.json` and the Rust mirror (the Rust file moved from `providers/anthropic.rs`). The fork's line accepting Databricks in Rust would now disagree with the JSON map, so it is dropped

Nothing else was absorbed. This is a minor release jump from the 1.106.x stable line, so several hunks needed hand merging. Upstream added an MCP discovery bypass to `_should_skip_budget_checks`, which now runs ahead of the fork's `should_skip_budget_checks_for_model` call. `access_group_endpoints.update_access_group` normalizes `listed_model_names` beside upstream's new `access_skill_names`. `messages/handler.py` keeps the fork's `_shared_kwargs` routing, so upstream's `AllAnthropicToolsValues` cast is gone from that call. Upstream also dropped the `json` import from the Responses streaming iterator and `Any` from `litellm/types/llms/anthropic.py`, both of which fork code used; `json` is imported again and `AnthropicResponseContentBlockServerToolUse.input` is now `dict[str, object]`

Three upstream-side tests were adapted. The price map schema test now rejects unknown keys, so the gpt-6.1-terra `cache_creation_input_token_cost_above_12hr*` fields joined its intended schema. The headroom guardrail drops `stream_options` itself on stream conversion, so the fork's headroom test reads it with `.get`. The new `test_translate_anthropic_tools_to_openai_leaves_tools_deepcopy_cannot_copy_untouched` expected `input_examples` merged into the function parameters, which the fork strips as an Anthropic-only field, so it now asserts the field stays out

### v1.106.6

Nothing absorbed. The patch release backports #46712, which limits gzip to the dashboard analytics routes and offloads compression in `litellm/proxy/middleware/gzip_middleware.py`. The fork does not touch that file, so the rebase from v1.106.5 applied cleanly and every fork hunk kept its line numbers

### v1.106.5

Nothing absorbed. The patch release backports #48599, which builds proxy-only failure logs from a metadata allowlist and ignores request-time GCS credentials. It adds code to `litellm/proxy/utils.py` above the fork's access-group hunks, which moved down 78 lines unchanged, and the rebase from v1.106.4 applied cleanly

### v1.106.1 through v1.106.4

Nothing absorbed. The four patch releases come from `stable/1.106.x` and stack on v1.106.0, so the fork commits were rebased straight onto v1.106.4. They mostly carry spend and cost fixes, batch cost fixes, a Bedrock count_tokens fallback, CA root and base image updates, dependency bumps and a cost map mirrored from main. Several touch fork-adjacent files without changing the fork's hunks

Two spots needed hand merging. Upstream's `AzureOpenAIGPT5Config.map_openai_params` now returns `OpenAIGPT5Config.map_openai_params` directly, so the fork keeps that result in a local and applies the `max_completion_tokens` floor before returning it. The import blocks of `messages/handler.py` and `responses_adapters/streaming_iterator.py` gained upstream's `AnthropicCacheControlHook` and `partial_responses_incomplete_event_on_disconnect` beside the fork's imports. The formatting-only fork hunks in `test_anthropic_experimental_pass_through_messages_handler.py` are upstream's own now

v1.106.2 backports the `dangerous-tool-use-2026-09-03` beta for `/v1/messages` requests that carry `safeguards` (#43955, #46102), which closes the stable-only gap noted under v1.104.0. The `/key/info` 400 fix and every patch listed above are still not upstream, so they all stay

### v1.106.0

Absorbed by the release:

- the claude-haiku-5-5 backport: the `claude-haiku-5-5` / `claude-haiku-5.5` cost map rows in both price JSONs, the over-100k and batch schema entries, the `ModelInfoBase` / `ModelInfo` fields, the explicit `_get_model_info_helper` kwargs, the Rust catalog fields, the `tests/unit/test_utils.py` whitelist entries, the cost calc tier tests, `tests/unit/test_claude_haiku_5_5_config.py` and the regenerated dashboard `ModelInfo` schema fields. v1.106.0 ships all of it (19 haiku-5 keys upstream vs the fork's 18, plus its own haiku config test), so the fork backport is dropped and upstream's rows are used

Nothing else was absorbed. Upstream refactored many fork-adjacent files, and the fork's hunks were carried onto the new names: private helpers became public with legacy `_` aliases (`is_model_cost_zero`, `get_models_from_access_groups`, `handle_authentication_error`, `hash_token_if_needed`, `ProxyDBLogger`), `auth_checks.py` gained `_deployments_served_for` for alias and wildcard resolution, and `litellm/types/llms/anthropic.py` swapped `BaseModel` for `LiteLLMBaseModel`, which the fork's new web search models now also use. The fork still carries `_get_deployments_for_model` because upstream's `_deployments_served_for` does not take `team_id` for team-scoped models. Upstream also moved both sanitize pipelines into `prepare_native_messages`, so the nameless tool_use repair is now wired there

The `/key/info` 400 fix (`info_key_fn` in `key_management_endpoints.py`) is still not upstream, and neither are the per-model budget exemption, the access-group listed models or the other patches listed above, so they all stay

### v1.105.1

Nothing absorbed. The patch release backports #44243 (batched daily model usage writes) and #44508 (log spend once for chat over the Responses bridge). Both touch `litellm/utils.py`, `litellm/proxy/utils.py` and `tests/unit/test_utils.py` beside the fork's hunks without changing them, and the fork never carried its own fix for either

### v1.105.0

Absorbed by the release:

- `litellm/anthropic_beta_headers_config.json` and the vertex_ai partner-models messages config: upstream allowlists `per-turn-control-2026-07-01` for vertex_ai and auto-adds it when messages carry `output_config`, the same change the fork carried, so the fork commit and its tests in `test_anthropic_messages_per_turn_control.py` and `test_vertex_ai_partner_models_anthropic_messages_config.py` are gone
- `model_prices_and_context_window.json`, `litellm/model_prices_and_context_window_backup.json`: the `bedrock_mantle/openai.gpt-6.1-sol` row ships upstream, so the fork backport is dropped and upstream's row is used
- `litellm/proxy/auth/auth_checks.py` `_is_cost_explicitly_configured`: upstream now resolves the group through `Router.get_model_list`, the intent of the fork's rewrite onto `_get_deployments_for_model`, so the function body is upstream's again

Upstream renamed `litellm/llms/anthropic/experimental_pass_through/` to `litellm/llms/anthropic/pass_through/` and moved `tests/test_litellm/proxy/` into `tests/unit/proxy/` (with `test_auth_checks.py` split, the fork's listed-models tests landing in `test_auth_checks_object_access_and_lookup.py`). The fork's files moved with them and their imports now use the new module path. Upstream also extracted the virtual-key checks of `_user_api_key_auth_builder` into `validate_resolved_virtual_key`, which is where the fork's `_should_skip_budget_checks` call now lives

v1.105.0 was cut from `main`. It has its own versions of every v1.104.1 and v1.104.2 stable backport (the Decisions API with the OpenAI provider and `/v1/systemone`, the pgbouncer and dependency bumps), so the fork carries none of them. The claude-haiku-5-5 rows and over-100k tier are still not upstream at v1.105.0 and stay

### v1.104.1 and v1.104.2

Nothing absorbed. The two patch releases touch fork-adjacent files (`litellm/proxy/_lazy_features.py`, `litellm/proxy/_types.py`, `litellm/utils.py`, `tests/unit/test_utils.py`, both price JSONs), but they only add code beside the fork's hunks. The new `/v1/decisions` and `/v1/systemone` routes (the Decisions API in `litellm/decisions/`) are a different surface from the fork's `/decider/` Vertex pass-through, so both stay

The `bedrock_mantle/openai.gpt-6.1-sol` row is still needed at v1.104.2. It first appears upstream in v1.105.0-rc.3, so drop it when the fork moves onto a 1.105 tag

The v1.103.x stable-only gaps are unchanged. v1.104.2 still lacks the Azure AI Foundry `dangerous-tool-use` beta for `safeguards` (`_with_dangerous_tool_use_beta_for_safeguards` in v1.103.2), and no 1.104.1 or 1.104.2 commit mentions #43642 or #43656. The fork carries neither

### v1.104.0

Nothing absorbed. Upstream moved most of `tests/test_litellm/` (everything but `proxy/`) and `tests/proxy_unit_tests/test_user_api_key_auth.py` into `tests/unit/`, and the fork's tests moved with them. The gpt-5.x anywhere-in-name detection now rides on upstream's new `_gpt_series_version` instead of the fork's own `_gpt_5_minor_version` helpers

v1.104.0 was cut from `main` and lacks some v1.103.x stable-only backports the fork had through v1.103.2: the `dangerous-tool-use-2026-09-03` beta on Azure AI Foundry when `safeguards` is set, and the spend key-owner recovery fixes (#43642, #43656). The fork carries neither. The `extra_body` cache-control backport (#43342) is covered by main's own rework of that hook

### v1.103.0


Absorbed by the release:

- `litellm/proxy/hooks/max_budget_limiter.py`: upstream deleted the duplicate user budget hook (auth already owns the check), so the fork's exemption patch and its hook tests in `test_model_budget_exempt.py` are gone. Paid fallback targets are now gated by upstream's `fallback_budget.py`, which the fork teaches about `skip_budget_checks`
- `litellm/litellm_core_utils/llm_cost_calc/utils.py`: upstream resolves a missing cache-write price to the input rate itself
- Dashboard team-member reset spend (`TeamInfo.tsx`, `TeamMemberTab.tsx`, `MemberTable.tsx`, `TableIconActionButton.tsx`, `networking.tsx`'s `teamMemberResetSpendCall`): upstream ships its own dialog and `useResetTeamMemberSpend` hook against the same endpoint

Redundant with upstream or with other fork code, found in the audit:

- `litellm/litellm_core_utils/litellm_logging.py`: faked-stream costing. Upstream's `_is_converted_stream_result` marks converted streams as streaming, so the cost is the same without it
- `litellm/llms/custom_httpx/llm_http_handler.py`: fake-stream context threading; model_id and cost come out the same without it
- `litellm/integrations/websearch_interception/transformation.py`: refactor onto the shared result-block builder, no behavior change
- `litellm/proxy/proxy_server.py` and `networking.tsx`: `/v1/models` dedupe. Upstream's `list(set(...))` already dedupes and the backend dedupe in `model_checks.py` stays
- `litellm/completion_extras/litellm_responses_transformation/transformation.py`: hosted-tool drop in `_convert_tools_to_responses_format` and the dangling `tool_choice` cleanup. The bridge handler strips hosted tools and the dangling `tool_choice` before the request reaches `litellm.completion`
- `VertexAIModelGardenOpenAIConfig.map_openai_params`: unwrapping a summary-wrapped `reasoning_effort`. `model_garden_reasoning.py` already replaces it with a plain tier for Qwen and GLM, the only Model Garden families behind the bridge. Another family would get the dict forwarded
- `litellm/litellm_core_utils/get_supported_openai_params.py`: the `openai/` Vertex branch was dead, since `ProviderConfigManager` returns the model-garden config first
- `litellm/router.py`: the `(team_id, model)` key type on `_zero_cost_cache`, left over from the team-keyed cache below
- `responses_adapters/streaming_iterator.py`: module-level `_content_block_*` / `_field` helpers duplicated upstream's inline events and `self._field`
- `OpenAIGPT5Config.is_model_gpt_5_6_plus_model`: only tests called it
- team-keyed zero-cost cache and the `team_id` parameter on `_is_model_cost_zero`: never took effect, since `get_model_group_info` resolves before the team is consulted. Zero-cost team-scoped models still do not skip budget checks, same as upstream
- `ModelInfo.skip_budget_checks` in `litellm/types/router.py`: `ModelInfo` accepts extra fields; `_is_model_budget_exempt` now requires the value to be exactly `True`, so a string `"false"` cannot exempt a model
- the chat adapter's hosted-tool predicate swap. Upstream's `_is_web_search_tool` stays and its test is upstream's again
- the fork's rewrite of the Responses output parser (reasoning, refusal and function-call handling duplicated upstream's)
- `cookbook/litellm_proxy_server/grafana_dashboard/background_jobs/grafana_dashboard.json`, the scratch `.pr_body_*.md` drafts, `mise.local.toml`, `local/*/Dockerfile` and the raised lint budget limits
- fork tests that pass unchanged on v1.103.0 code: cache-write price fallback, choice-less stream role and usage chunks, empty-choices lead chunk, tool-result-always-emits-a-tool-message, `stop_sequences` mapping, unclosed tool-call brace repair, unopened-item block close, access-group dedupe, the gpt-5.6 Responses bridge checks in `test_main.py` and the `completion_extras` incomplete-output tests

v1.103.0 was cut from `main` and lacked some v1.102.1 stable backports, notably forwarding Claude Code's `safeguards` field on `/v1/messages`. v1.103.2 restores them (`ANTHROPIC_ONLY_REQUEST_KEYS` carries `output_config` and `safeguards` again, plus the `dangerous-tool-use-2026-09-03` beta on Bedrock/Vertex/Foundry), so the fork carries nothing for it

### v1.102.1

- `tests/test_litellm/proxy/auth/test_user_api_key_auth.py`: the `timezone` import fix
- `litellm/litellm_core_utils/streaming_chunk_builder_utils.py`: role fallback on choice-less streams; upstream's `_get_role_from_chunks` / `_role_of_choice` already handle it
- `litellm/llms/anthropic/experimental_pass_through/adapters/tool_schema.py`: `drop_uncompilable_patterns` duplicated upstream's `drop_non_python_regex_patterns` (#40485), which passes every case the fork's tests covered. The bridge now calls the upstream function
- `litellm/llms/anthropic/experimental_pass_through/adapters/streaming_iterator.py`: choice-less guards in the translation loop, `_is_blank_delta`, `_should_start_new_content_block` and the widened `_with_refusal_stop_details`. v1.102.1's `_handle_choiceless_chunk` short-circuit runs first, so they could never fire

Not dropped: the `no-default-models` strip in `litellm/proxy/auth/model_checks.py`. v1.102.1's `append_unique` hides the sentinel from the output, but a key whose model list is only the sentinel still wins the key-vs-team branch, so access-group team models never surface without the fork's strip

### v1.101.0

- `litellm/proxy/management_endpoints/key_management_endpoints.py`: upstream captures `team_id` before the defaults loop itself; the file now matches upstream
- `litellm/llms/anthropic/experimental_pass_through/adapters/transformation.py`: upstream ships `_translate_stop_sequences_to_openai`; the fork's copy and its duplicate call are gone
- `model_prices_and_context_window.json`, `litellm/model_prices_and_context_window_backup.json`: identical to upstream; the fork carries no pricing data. Azure GPT-5.6 deployments need `model_info.base_model` because Azure echoes a dated snapshot id the map does not list
- Dockerfiles: the wolfi glibc 2.44 and Python 3.13 pin fixes the fork was based on are part of v1.101.0
