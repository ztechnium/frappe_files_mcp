# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import frappe

ENDPOINT_PATH = "/api/method/frappe_files_mcp.mcp.gateway.endpoint"
DOWNLOAD_PATH = "/api/method/frappe_files_mcp.mcp.gateway.download"
RESOURCE_SCHEME = "frappe-file://delivery/"

TICKET_CACHE_PREFIX = "frappe_files_mcp:ticket:"
DELIVERY_KEY_CACHE_PREFIX = "frappe_files_mcp:delivery-key:"
STAGING_SUBDIR = "private/frappe-files-mcp-staging"
TICKET_TTL_SECONDS = 300
LOGGER_NAME = "frappe_files_mcp"

DEFAULT_ALLOWED_UPLOAD_HOSTS: tuple[str, ...] = (
	"files.oaiusercontent.com",
	"*.oaiusercontent.com",
	"chatgpt.com",
	"cdn.openai.com",
	"oaisdmntprdenmarkeast.blob.core.windows.net",
)

DEFAULT_ALLOWED_MIME_TYPES: tuple[str, ...] = (
	"application/pdf",
	"image/png",
	"image/jpeg",
	"image/webp",
	"text/plain",
	"text/csv",
	"application/json",
	"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
	"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
)


@dataclass(frozen=True)
class RuntimeConfig:
	enabled: bool
	max_file_size_mb: int
	max_files_per_call: int
	transfer_timeout_seconds: int
	allowed_upload_hosts: tuple[str, ...]
	allowed_mime_types: tuple[str, ...]
	require_malware_scan: bool
	enable_pdf_vision: bool
	max_pdf_vision_pages: int
	allowed_print_formats: dict[str, list[str]]

	@property
	def max_file_size_bytes(self) -> int:
		return self.max_file_size_mb * 1024 * 1024


def _split_lines(raw: str | list | tuple | None, default: tuple[str, ...]) -> tuple[str, ...]:
	if not raw:
		return default
	if isinstance(raw, (list, tuple)):
		items = tuple(str(item).strip().lower() for item in raw if str(item).strip())
		return items or default
	items = tuple(
		item.strip().lower()
		for item in re.split(r"[\n,]+", str(raw))
		if item.strip()
	)
	return items or default


def _parse_print_formats(raw: str | dict | None) -> dict[str, list[str]]:
	if not raw:
		return {}
	if isinstance(raw, dict):
		return {str(k): [str(x) for x in v] for k, v in raw.items() if isinstance(v, list)}
	try:
		parsed = json.loads(str(raw))
		if isinstance(parsed, dict):
			return {str(k): [str(x) for x in v] for k, v in parsed.items() if isinstance(v, list)}
	except ValueError:
		pass
	return {}


def get_settings() -> RuntimeConfig:
	"""Load runtime config from Frappe Files MCP Settings with site_config fallback."""
	conf = getattr(frappe, "conf", None) or {}
	site_fallback = conf.get("frappe_files_mcp") if isinstance(conf, dict) else {}
	if not isinstance(site_fallback, dict):
		site_fallback = {}

	doc = None
	try:
		if frappe.db and frappe.db.exists("DocType", "Frappe Files MCP Settings"):
			doc = frappe.get_cached_doc("Frappe Files MCP Settings")
	except Exception:
		doc = None

	def _val(key: str, default):
		if doc is not None and doc.get(key) is not None:
			return doc.get(key)
		if key in site_fallback:
			return site_fallback[key]
		return default

	return RuntimeConfig(
		enabled=bool(int(_val("enabled", 1))),
		max_file_size_mb=max(1, int(_val("max_file_size_mb", 20) or 20)),
		max_files_per_call=max(1, int(_val("max_files_per_call", 5) or 5)),
		transfer_timeout_seconds=max(5, int(_val("transfer_timeout_seconds", 120) or 120)),
		allowed_upload_hosts=_split_lines(_val("allowed_upload_hosts", None), DEFAULT_ALLOWED_UPLOAD_HOSTS),
		allowed_mime_types=_split_lines(_val("allowed_mime_types", None), DEFAULT_ALLOWED_MIME_TYPES),
		require_malware_scan=bool(int(_val("require_malware_scan", 0))),
		enable_pdf_vision=bool(int(_val("enable_pdf_vision", 1))),
		max_pdf_vision_pages=max(1, int(_val("max_pdf_vision_pages", 5) or 5)),
		allowed_print_formats=_parse_print_formats(_val("allowed_print_formats_json", None)),
	)


def https_origin() -> str:
	"""Derive the public HTTPS origin from the active request or site URL."""
	req = getattr(getattr(frappe, "local", None), "request", None)
	if req is not None:
		proto = (req.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
		host = (req.headers.get("X-Forwarded-Host") or req.headers.get("Host") or "").split(",")[0].strip()
		if host:
			is_local = host.startswith("localhost") or host.startswith("127.0.0.1")
			scheme = proto or ("http" if is_local else "https")
			if not is_local and scheme == "http":
				scheme = "https"
			return f"{scheme}://{host}".rstrip("/")
		if getattr(req, "host_url", None):
			parsed = urlsplit(req.host_url)
			is_local = parsed.hostname in ("localhost", "127.0.0.1")
			scheme = "http" if (is_local and parsed.scheme == "http") else "https"
			return f"{scheme}://{parsed.netloc}".rstrip("/")

	site_url = frappe.utils.get_url()
	parsed = urlsplit(site_url)
	is_local = parsed.hostname in ("localhost", "127.0.0.1")
	scheme = "http" if (is_local and parsed.scheme == "http") else "https"
	return f"{scheme}://{parsed.netloc}".rstrip("/")


def get_mcp_endpoint_url() -> str:
	return f"{https_origin()}{ENDPOINT_PATH}"


def get_download_url(ticket: str) -> str:
	return f"{https_origin()}{DOWNLOAD_PATH}?ticket={ticket}"
