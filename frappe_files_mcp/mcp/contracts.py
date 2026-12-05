# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TransferError(Exception):
	"""Domain error raised during file staging, validation, or delivery."""

	def __init__(self, code: str, message: str, details: dict[str, Any] | None = None):
		super().__init__(message)
		self.code = code
		self.details = details or {}


class StrictModel(BaseModel):
	model_config = ConfigDict(extra="forbid")


class FileSourceInput(StrictModel):
	"""Represents a single incoming file via ChatGPT fileParams, base64, or existing File ID."""

	download_url: str | None = Field(
		default=None,
		description="HTTPS download URL provided by ChatGPT openai/fileParams.",
	)
	url: str | None = Field(
		default=None,
		description="Alias for download_url.",
	)
	file_id: str | None = Field(
		default=None,
		description="Optional client-side file identifier.",
	)
	filename: str | None = Field(
		default=None,
		description="Original filename including extension.",
	)
	mime_type: str | None = Field(
		default=None,
		description="Declared MIME type of the file.",
	)
	content_base64: str | None = Field(
		default=None,
		description="Base64-encoded file content for direct small uploads.",
	)
	source_file_id: str | None = Field(
		default=None,
		description="Existing Frappe File document name (e.g. 'f123abc') to attach.",
	)


@dataclass(frozen=True)
class StagedFile:
	staging_path: str
	filename: str
	mime_type: str
	size_bytes: int
	sha256: str
	source_kind: Literal["openai_file_param", "base64", "erp_file_id"]
	existing_file_name: str | None = None


def flatten_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
	"""Inline $defs references so ChatGPT openai/fileParams receives a flat JSON Schema."""
	defs = schema.get("$defs")
	if not isinstance(defs, dict) or not defs:
		return schema

	def _resolve(node: Any, seen: set[str]) -> Any:
		if isinstance(node, list):
			return [_resolve(item, seen) for item in node]
		if not isinstance(node, dict):
			return node
		ref = node.get("$ref")
		if isinstance(ref, str) and ref.startswith("#/$defs/"):
			def_name = ref[len("#/$defs/") :]
			if def_name in defs and def_name not in seen:
				merged = dict(defs[def_name])
				for k, v in node.items():
					if k != "$ref":
						merged[k] = v
				return _resolve(merged, seen | {def_name})
		return {k: _resolve(v, seen) for k, v in node.items() if k != "$defs"}

	flattened = _resolve(schema, set())
	if isinstance(flattened, dict):
		flattened.pop("$defs", None)
	return flattened
