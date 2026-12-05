# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote

import orjson
from pydantic import Field, ValidationError
from werkzeug.wrappers import Response

import frappe
from frappe.mcp import protocol
from frappe.mcp.protocol import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, PARSE_ERROR, McpError
from frappe.mcp.server import server_configuration
from frappe.mcp.tools import (
	CompactJsonSchema,
	ToolResult,
	call as call_core_tool,
	definitions as core_tool_definitions,
	error_result,
	success_result,
	validation_message,
)

from frappe_files_mcp.mcp import attachments, exports
from frappe_files_mcp.mcp.config import RESOURCE_SCHEME, get_settings, https_origin
from frappe_files_mcp.mcp.contracts import FileSourceInput, StrictModel, TransferError, flatten_json_schema
from frappe_files_mcp.mcp.permissions import ensure_desk_user


class EmptyArgs(StrictModel):
	pass


class ListAttachmentsArgs(StrictModel):
	doctype: str = Field(min_length=1, description="Target Frappe DocType.")
	name: str = Field(min_length=1, description="Target document name.")
	limit: int = Field(default=50, ge=1, le=200)
	cursor: int = Field(default=0, ge=0)


class GetAttachmentArgs(StrictModel):
	file_id: str = Field(min_length=1, description="Frappe File document name.")
	include_images: bool = Field(
		default=True,
		description="Include native MCP image content blocks for images and scanned PDFs.",
	)
	max_chars: int = Field(default=30000, ge=500, le=100000)


class UploadAndAttachFilesArgs(StrictModel):
	doctype: str = Field(min_length=1, description="Target Frappe DocType.")
	name: str = Field(min_length=1, description="Target document name.")
	files: list[FileSourceInput] = Field(
		min_length=1,
		description="Files to attach (ChatGPT openai/fileParams, base64, or existing File ID).",
	)
	fieldname: str | None = Field(
		default=None,
		description="Optional Attach or Attach Image fieldname to bind the uploaded file to.",
	)
	is_private: int = Field(default=1, ge=0, le=1)
	overwrite: bool = Field(
		default=False,
		description="Set true to replace an existing file in the target Attach field.",
	)


class CreateDocumentWithFilesArgs(StrictModel):
	doctype: str = Field(min_length=1, description="Target Frappe DocType to create.")
	values: dict[str, Any] = Field(
		default_factory=dict,
		description="Field values for the new document.",
	)
	files: list[FileSourceInput] = Field(
		min_length=1,
		description="Files to stage, validate, and attach atomically with the new document.",
	)
	fieldname: str | None = Field(
		default=None,
		description="Optional Attach or Attach Image fieldname on the new document.",
	)
	submit: bool = Field(default=False, description="Submit the document after attaching files.")
	is_private: int = Field(default=1, ge=0, le=1)


class ListReportsArgs(StrictModel):
	search: str | None = Field(default=None, description="Optional search term for report name or DocType.")
	module: str | None = Field(default=None, description="Optional module filter.")
	limit: int = Field(default=50, ge=1, le=200)


class RunAndExportReportArgs(StrictModel):
	report_name: str = Field(min_length=1, description="Exact Frappe Report name.")
	filters: dict[str, Any] = Field(default_factory=dict, description="Report filter key-value pairs.")
	export_format: str = Field(
		default="json",
		description="Output format: 'json', 'xlsx', or 'pdf'.",
	)
	page: int = Field(default=1, ge=1)
	page_size: int = Field(default=50, ge=1, le=500)


class ExportDocumentPdfArgs(StrictModel):
	doctype: str = Field(min_length=1, description="Target Frappe DocType.")
	name: str = Field(min_length=1, description="Target document name.")
	print_format: str | None = Field(default=None, description="Optional Print Format name.")
	letterhead: str | None = Field(default=None, description="Optional Letter Head name.")
	no_letterhead: bool = Field(default=False, description="Set true to omit letterhead.")


@dataclass(frozen=True)
class FileToolSpec:
	name: str
	description: str
	arguments: type[StrictModel]
	handler: Callable[..., Any]
	annotations: dict[str, Any]
	file_params: tuple[str, ...] = ()

	def definition(self) -> dict[str, Any]:
		raw_schema = self.arguments.model_json_schema(schema_generator=CompactJsonSchema)
		input_schema = flatten_json_schema(raw_schema)
		defn: dict[str, Any] = {
			"name": self.name,
			"description": self.description,
			"inputSchema": input_schema,
			"annotations": self.annotations,
		}
		if self.file_params:
			defn["_meta"] = {"openai/fileParams": list(self.file_params)}
		return defn


FILE_TOOLS: tuple[FileToolSpec, ...] = (
	FileToolSpec(
		name="get_file_capabilities",
		description="Return Frappe Files MCP upload limits, allowed MIME types, and ChatGPT file capabilities.",
		arguments=EmptyArgs,
		handler=attachments.get_file_capabilities,
		annotations={"readOnlyHint": True, "openWorldHint": False},
	),
	FileToolSpec(
		name="list_attachments",
		description="List private and public File attachments on any readable Frappe document.",
		arguments=ListAttachmentsArgs,
		handler=attachments.list_attachments,
		annotations={"readOnlyHint": True, "openWorldHint": False},
	),
	FileToolSpec(
		name="get_attachment",
		description="Read a private or public File attachment with native MCP image vision, text extraction, and a 5-minute single-actor download ticket.",
		arguments=GetAttachmentArgs,
		handler=attachments.get_attachment,
		annotations={"readOnlyHint": True, "openWorldHint": False},
	),
	FileToolSpec(
		name="upload_and_attach_files",
		description="Privately attach files (from ChatGPT openai/fileParams, base64, or existing File ID) to any authorized Frappe document.",
		arguments=UploadAndAttachFilesArgs,
		handler=attachments.upload_and_attach_files,
		annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
		file_params=("files",),
	),
	FileToolSpec(
		name="create_document_with_files",
		description="Atomically stage and validate files first, then create any authorized Frappe document and attach them.",
		arguments=CreateDocumentWithFilesArgs,
		handler=attachments.create_document_with_files,
		annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
		file_params=("files",),
	),
	FileToolSpec(
		name="list_reports",
		description="List enabled Frappe Reports that the current user has permission to run.",
		arguments=ListReportsArgs,
		handler=exports.list_reports,
		annotations={"readOnlyHint": True, "openWorldHint": False},
	),
	FileToolSpec(
		name="run_and_export_report",
		description="Run any permitted Frappe Query/Script Report and return paginated JSON rows plus optional XLSX or PDF download tickets.",
		arguments=RunAndExportReportArgs,
		handler=exports.run_and_export_report,
		annotations={"readOnlyHint": True, "openWorldHint": False},
	),
	FileToolSpec(
		name="export_document_pdf",
		description="Render any readable, printable Frappe document to PDF and return a 5-minute single-actor download ticket.",
		arguments=ExportDocumentPdfArgs,
		handler=exports.export_document_pdf,
		annotations={"readOnlyHint": True, "openWorldHint": False},
	),
)

_FILE_TOOL_MAP: dict[str, FileToolSpec] = {spec.name: spec for spec in FILE_TOOLS}


def all_tool_definitions() -> list[dict[str, Any]]:
	"""Return all 13 Frappe core MCP tools plus the 8 file/report tools."""
	core = list(core_tool_definitions())
	custom = [spec.definition() for spec in FILE_TOOLS]
	return [*core, *custom]


def _oauth_challenge_headers() -> dict[str, str]:
	metadata_url = f"{https_origin()}/.well-known/oauth-protected-resource"
	return {"WWW-Authenticate": f'Bearer resource_metadata="{metadata_url}"'}


def _json_rpc_response(
	body: dict[str, Any],
	status: int = 200,
	headers: dict[str, str] | None = None,
) -> Response:
	from frappe.utils.response import json_handler

	resp = Response(
		json.dumps(body, default=json_handler),
		status=status,
		mimetype="application/json",
	)
	if headers:
		for k, v in headers.items():
			resp.headers[k] = v
	return resp


def _call_custom_tool(spec: FileToolSpec, raw_args: dict[str, Any]) -> dict[str, Any]:
	try:
		validated = spec.arguments.model_validate(raw_args or {})
	except ValidationError as exc:
		return error_result(validation_message(exc))

	try:
		result = spec.handler(**validated.model_dump())
	except (TransferError, frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError) as exc:
		return error_result(str(exc))

	if isinstance(result, ToolResult):
		return success_result(result.value, result.content)
	return success_result(result)


def _handle_resources_read(params: dict[str, Any]) -> dict[str, Any]:
	uri = params.get("uri")
	if not isinstance(uri, str) or not uri.startswith(RESOURCE_SCHEME):
		raise McpError(INVALID_PARAMS, f"Resource URI must start with '{RESOURCE_SCHEME}'.")

	token = uri[len(RESOURCE_SCHEME) :].strip()
	record = exports.consume_ticket(token, frappe.session.user)
	raw, _filename, mime_type = exports.read_ticket_bytes(record)

	if mime_type.startswith("text/") or mime_type == "application/json":
		return {
			"contents": [
				{
					"uri": uri,
					"mimeType": mime_type,
					"text": raw.decode("utf-8", errors="replace"),
				}
			]
		}
	return {
		"contents": [
			{
				"uri": uri,
				"mimeType": mime_type,
				"blob": base64.b64encode(raw).decode("ascii"),
			}
		]
	}


def _dispatch_rpc(method: str, params: dict[str, Any], version: str) -> dict[str, Any]:
	if method == "initialize":
		if (
			not isinstance(params.get("protocolVersion"), str)
			or not isinstance(params.get("capabilities"), dict)
		):
			raise McpError(INVALID_PARAMS, "initialize requires protocolVersion and capabilities")
		return {
			"protocolVersion": version if version in protocol.SUPPORTED_VERSIONS else protocol.LEGACY_VERSION,
			"capabilities": {
				"tools": {"listChanged": False},
				"resources": {"subscribe": False, "listChanged": False},
			},
			**server_configuration(),
		}

	if method == "ping":
		return {}

	if method == "server/discover":
		return {
			"supportedVersions": list(protocol.SUPPORTED_VERSIONS),
			"capabilities": {"tools": {}, "resources": {}},
			**server_configuration(),
			"ttlMs": 3600000,
			"cacheScope": "private",
		}

	if method == "tools/list":
		return {
			"tools": all_tool_definitions(),
			"ttlMs": 3600000,
			"cacheScope": "private",
		}

	if method == "tools/call":
		name = params.get("name")
		if not isinstance(name, str):
			raise McpError(INVALID_PARAMS, "Tool name must be a string")
		if name in _FILE_TOOL_MAP:
			return _call_custom_tool(_FILE_TOOL_MAP[name], params.get("arguments", {}))
		return call_core_tool(params)

	if method == "resources/read":
		return _handle_resources_read(params)

	raise McpError(METHOD_NOT_FOUND, f"Unknown MCP method: {method}", status=404)


@frappe.whitelist(allow_guest=True)
def endpoint() -> Response:
	"""Unified OAuth-protected Streamable HTTP MCP gateway."""
	config = get_settings()
	if not config.enabled:
		return _json_rpc_response(
			protocol.error_envelope(
				None,
				McpError(INVALID_REQUEST, "Frappe Files MCP is disabled.", status=404),
				protocol.LEGACY_VERSION,
			),
			status=404,
		)

	req = frappe.local.request
	if req.method != "POST":
		return _json_rpc_response(
			protocol.error_envelope(
				None,
				McpError(INVALID_REQUEST, "Only POST is supported", status=405),
				protocol.LEGACY_VERSION,
			),
			status=405,
			headers={"Allow": "POST"},
		)

	if frappe.session.user == "Guest":
		return _json_rpc_response(
			protocol.error_envelope(
				None,
				McpError(INVALID_REQUEST, "Authentication required", status=401),
				protocol.LEGACY_VERSION,
			),
			status=401,
			headers=_oauth_challenge_headers(),
		)

	try:
		ensure_desk_user()
	except frappe.PermissionError as exc:
		return _json_rpc_response(
			protocol.error_envelope(
				None,
				McpError(INVALID_REQUEST, str(exc), status=403),
				protocol.LEGACY_VERSION,
			),
			status=403,
		)

	try:
		payload = orjson.loads(req.get_data())
	except (ValueError, UnicodeDecodeError):
		return _json_rpc_response(
			protocol.error_envelope(
				None,
				McpError(PARSE_ERROR, "Body is not valid JSON"),
				protocol.LEGACY_VERSION,
			),
			status=400,
		)

	if (
		not isinstance(payload, dict)
		or payload.get("jsonrpc") != "2.0"
		or not isinstance(payload.get("method"), str)
		or not isinstance(payload.get("params", {}), dict)
	):
		return _json_rpc_response(
			protocol.error_envelope(
				None,
				McpError(INVALID_REQUEST, "Body must be a valid JSON-RPC 2.0 request"),
				protocol.LEGACY_VERSION,
			),
			status=400,
		)

	req_id = payload.get("id")
	params = payload.get("params", {})
	version = req.headers.get("MCP-Protocol-Version") or protocol.LEGACY_VERSION
	if version not in protocol.SUPPORTED_VERSIONS:
		version = protocol.LEGACY_VERSION

	if "id" not in payload:
		return Response(status=202)

	try:
		result = _dispatch_rpc(payload["method"], params, version)
		return _json_rpc_response(protocol.result_envelope(req_id, result, version))
	except McpError as exc:
		return _json_rpc_response(
			protocol.error_envelope(req_id, exc, version),
			status=exc.http_status_code,
		)
	except (TransferError, frappe.PermissionError) as exc:
		status = 403 if isinstance(exc, frappe.PermissionError) else 400
		return _json_rpc_response(
			protocol.error_envelope(req_id, McpError(INVALID_PARAMS, str(exc), status=status), version),
			status=status,
		)


@frappe.whitelist(allow_guest=True)
def download(ticket: str | None = None) -> Response:
	"""Serve a 5-minute single-actor authenticated file or export ticket."""
	config = get_settings()
	if not config.enabled:
		return Response("Frappe Files MCP is disabled.", status=404)

	if frappe.session.user == "Guest":
		return Response(
			"Authentication required",
			status=401,
			headers=_oauth_challenge_headers(),
		)

	try:
		ensure_desk_user()
		record = exports.consume_ticket(ticket or "", frappe.session.user)
		raw, filename, mime_type = exports.read_ticket_bytes(record)
	except frappe.PermissionError as exc:
		return Response(str(exc), status=403)
	except TransferError as exc:
		status = 404 if exc.code in ("ticket_not_found", "export_expired") else 400
		return Response(str(exc), status=status)

	encoded_name = quote(filename)
	return Response(
		raw,
		status=200,
		mimetype=mime_type,
		headers={
			"Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{encoded_name}",
			"Cache-Control": "private, no-store",
			"X-Content-Type-Options": "nosniff",
		},
	)
