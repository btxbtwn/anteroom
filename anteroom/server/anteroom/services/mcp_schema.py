"""Shared MCP tool schema builders, annotations, and argument helpers."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

READ_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
WRITE_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
IDEMPOTENT_WRITE_ANNOTATIONS: dict[str, bool] = {
    **WRITE_ANNOTATIONS,
    "idempotentHint": True,
}
DELETE_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}

CONV_ID_SCHEMA: dict[str, Any] = {"type": "string", "description": "Listing / conversation ID."}


def prop(
    kind: str,
    description: str | None = None,
    *,
    enum: Iterable[Any] | None = None,
    default: Any = ...,
    minimum: int | float | None = None,
    maximum: int | float | None = None,
    exclusive_min: int | float | None = None,
    min_length: int | None = None,
    max_length: int | None = None,
    fmt: str | None = None,
    items: dict[str, Any] | None = None,
    min_items: int | None = None,
    max_items: int | None = None,
    unique_items: bool | None = None,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
    additional_properties: bool | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"type": kind}
    if description is not None:
        out["description"] = description
    if enum is not None:
        out["enum"] = list(enum)
    if default is not ...:
        out["default"] = default
    if minimum is not None:
        out["minimum"] = minimum
    if maximum is not None:
        out["maximum"] = maximum
    if exclusive_min is not None:
        out["exclusiveMinimum"] = exclusive_min
    if min_length is not None:
        out["minLength"] = min_length
    if max_length is not None:
        out["maxLength"] = max_length
    if fmt is not None:
        out["format"] = fmt
    if items is not None:
        out["items"] = items
    if min_items is not None:
        out["minItems"] = min_items
    if max_items is not None:
        out["maxItems"] = max_items
    if unique_items is not None:
        out["uniqueItems"] = unique_items
    if properties is not None:
        out["properties"] = properties
    if required is not None:
        out["required"] = required
    if additional_properties is not None:
        out["additionalProperties"] = additional_properties
    return out


def tool_def(
    name: str,
    title: str,
    description: str,
    properties: dict[str, Any] | None = None,
    *,
    required: list[str] | None = None,
    annotations: dict[str, bool] = READ_ANNOTATIONS,
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties or {}}
    if required:
        schema["required"] = required
    schema["additionalProperties"] = False
    return {
        "name": name,
        "title": title,
        "description": description,
        "annotations": annotations,
        "inputSchema": schema,
    }
