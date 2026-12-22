import hashlib
import re
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from litellm.litellm_core_utils.tool_fields import (
    OPENAI_MAX_TOOL_NAME_LENGTH,
    TOOL_NAME_HASH_LENGTH,
    TOOL_NAME_PREFIX_LENGTH,
)

_FIELDS: Final = TypeAdapter(dict[str, object])
_OBJECTS: Final = TypeAdapter(tuple[object, ...])
_ACCEPTED_NAME: Final = re.compile(r"_*[a-zA-Z][a-zA-Z0-9_-]*(\._*[a-zA-Z][a-zA-Z0-9_-]*)*")
_REFUSED_CHARACTER: Final = re.compile(r"[^a-zA-Z0-9_-]")
_NAMED_TYPES: Final = frozenset({"function", "function_call", "namespace"})
_NO_NAMES: Final[Mapping[str, str]] = MappingProxyType({})


class _DeclaredMember(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str | None = None


class _DeclaredTool(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str | None = None
    tools: tuple[_DeclaredMember, ...] = ()


class _DeclaredParams(BaseModel):
    model_config = ConfigDict(frozen=True)
    tools: tuple[_DeclaredTool, ...] = ()


class _DeclaredCall(BaseModel):
    model_config = ConfigDict(frozen=True)
    optional_params: _DeclaredParams = _DeclaredParams()


def muse_tool_name(name: str) -> str:
    """Muse refuses a name over 64 characters, or one with a dot-separated part that does not start with a letter.

    The hash of the original keeps rewritten names distinct, and equal across the turns of a conversation.
    """
    if not name or (len(name) <= OPENAI_MAX_TOOL_NAME_LENGTH and _ACCEPTED_NAME.fullmatch(name)):
        return name
    cleaned: Final = _REFUSED_CHARACTER.sub("_", name)
    readable: Final = cleaned if _ACCEPTED_NAME.fullmatch(cleaned) else f"mcp_{cleaned}"
    digest: Final = hashlib.sha256(name.encode()).hexdigest()[:TOOL_NAME_HASH_LENGTH]
    return f"{readable[:TOOL_NAME_PREFIX_LENGTH]}_{digest}"


def renamed(item: object, rename: Callable[[str], str]) -> object:
    if not isinstance(item, BaseModel | Mapping):
        return item
    fields: Final = _FIELDS.validate_python(item.model_dump() if isinstance(item, BaseModel) else item)
    if fields.get("type") not in _NAMED_TYPES:
        return item if isinstance(item, BaseModel) else fields
    names: Final = {
        key: rename(value) for key, value in fields.items() if key in ("name", "namespace") and isinstance(value, str)
    }
    update: Final = {**names, **({"tools": renamed_all(fields["tools"], rename)} if "tools" in fields else {})}
    return item.model_copy(update=update) if isinstance(item, BaseModel) else {**fields, **update}


def renamed_all(items: object, rename: Callable[[str], str]) -> object:
    if not isinstance(items, list | tuple):
        return items
    return [renamed(item, rename) for item in _OBJECTS.validate_python(items)]


def _declared_names(tool: _DeclaredTool) -> Iterator[tuple[str, str]]:
    if not tool.name:
        return
    yield muse_tool_name(tool.name), tool.name
    for member in tool.tools:
        if member.name:
            yield muse_tool_name(member.name), member.name
            yield f"{muse_tool_name(tool.name)}.{muse_tool_name(member.name)}", f"{tool.name}.{member.name}"


def rewritten_names(model_call_details: object) -> Mapping[str, str]:
    """Names this request sent to Muse in place of the caller's, mapped back to the caller's."""
    try:
        tools: Final = _DeclaredCall.model_validate(model_call_details).optional_params.tools
    except ValidationError:
        return _NO_NAMES
    pairs: Final = (pair for tool in tools for pair in _declared_names(tool))  # comprehension-ok: flattens one level
    return MappingProxyType({sent: original for sent, original in pairs if sent != original})


def with_original_names(payload: Mapping[str, object], names: Mapping[str, str]) -> Mapping[str, object]:
    """Restore the caller's names in a Responses object or one of its stream events."""
    if not names:
        return payload

    def original(name: str) -> str:
        return names.get(name, name)

    name: Final = payload.get("name")
    response: Final = payload.get("response")
    return {
        **payload,
        **({"name": original(name)} if isinstance(name, str) else {}),
        **({"item": renamed(payload["item"], original)} if "item" in payload else {}),
        **{key: renamed_all(payload[key], original) for key in ("output", "tools") if key in payload},
        **(
            {"response": with_original_names(_FIELDS.validate_python(response), names)}
            if isinstance(response, Mapping)
            else {}
        ),
    }
