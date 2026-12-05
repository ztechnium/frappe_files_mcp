# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import html as html_lib
import mimetypes
import secrets
import uuid
from pathlib import Path
from typing import Any

import frappe

from frappe_files_mcp.mcp.config import (
	RESOURCE_SCHEME,
	STAGING_SUBDIR,
	TICKET_CACHE_PREFIX,
	TICKET_TTL_SECONDS,
	get_download_url,
	get_settings,
)
from frappe_files_mcp.mcp.contracts import TransferError
from frappe_files_mcp.mcp.permissions import ensure_print_access, ensure_report_access


def issue_ticket(user: str, payload: dict[str, Any]) -> dict[str, Any]:
	"""Issue a 5-minute single-actor download ticket stored in Redis cache."""
	token = secrets.token_urlsafe(32)
	record = {"user": user, **payload}
	frappe.cache.set_value(
		f"{TICKET_CACHE_PREFIX}{token}",
		record,
		expires_in_sec=TICKET_TTL_SECONDS,
	)
	return {
		"ticket": token,
		"download_url": get_download_url(token),
		"resource_uri": f"{RESOURCE_SCHEME}{token}",
		"expires_in_seconds": TICKET_TTL_SECONDS,
	}


def consume_ticket(token: str, current_user: str) -> dict[str, Any]:
	"""Validate a ticket belongs to current_user and return its payload."""
	if not token:
		raise TransferError("missing_ticket", "Download ticket is required.")
	record = frappe.cache.get_value(f"{TICKET_CACHE_PREFIX}{token}")
	if not isinstance(record, dict):
		raise TransferError("ticket_not_found", "Download ticket is invalid or expired.")
	if record.get("user") != current_user:
		raise frappe.PermissionError("This download ticket belongs to another user.")
	return record


def issue_file_ticket(file_doc, user: str) -> dict[str, Any]:
	mime_type = (
		mimetypes.guess_type(file_doc.file_name or "")[0]
		or "application/octet-stream"
	)
	return issue_ticket(
		user,
		{
			"kind": "file",
			"file_name": file_doc.name,
			"filename": file_doc.file_name or file_doc.name,
			"mime_type": mime_type,
		},
	)


def issue_bytes_ticket(content: bytes, filename: str, mime_type: str, user: str) -> dict[str, Any]:
	site_path = Path(frappe.get_site_path())
	staging = site_path / STAGING_SUBDIR
	staging.mkdir(parents=True, exist_ok=True)
	export_path = staging / f"export-{uuid.uuid4().hex}"
	export_path.write_bytes(content)
	return issue_ticket(
		user,
		{
			"kind": "export",
			"staging_path": str(export_path),
			"filename": filename,
			"mime_type": mime_type,
		},
	)


def read_ticket_bytes(record: dict[str, Any]) -> tuple[bytes, str, str]:
	"""Load bytes, filename, and mime_type for a validated ticket."""
	kind = record.get("kind")
	if kind == "file":
		file_doc = frappe.get_doc("File", record["file_name"])
		from frappe_files_mcp.mcp.permissions import ensure_file_read

		ensure_file_read(file_doc)
		content = file_doc.get_content()
		raw = content if isinstance(content, bytes) else str(content).encode("utf-8")
		return raw, record["filename"], record["mime_type"]

	if kind == "export":
		path = Path(record["staging_path"])
		if not path.is_file():
			raise TransferError("export_expired", "Exported file is no longer available.")
		return path.read_bytes(), record["filename"], record["mime_type"]

	raise TransferError("invalid_ticket", "Unsupported ticket kind.")


def list_reports(
	search: str | None = None,
	module: str | None = None,
	limit: int = 50,
) -> dict[str, Any]:
	"""List enabled Frappe Reports accessible to the current user."""
	filters: dict[str, Any] = {"disabled": 0}
	if module:
		filters["module"] = module
	or_filters = None
	if search:
		or_filters = [
			["Report", "name", "like", f"%{search}%"],
			["Report", "ref_doctype", "like", f"%{search}%"],
		]

	rows = frappe.get_all(
		"Report",
		fields=["name", "report_name", "ref_doctype", "report_type", "module", "is_standard"],
		filters=filters,
		or_filters=or_filters,
		order_by="name asc",
		limit_page_length=min(max(1, limit), 200),
	)

	permitted = []
	for row in rows:
		ref_dt = row.get("ref_doctype")
		if ref_dt and frappe.has_permission(ref_dt, "report"):
			permitted.append(row)

	return {"reports": permitted, "count": len(permitted)}


def _render_report_html(report_name: str, columns: list[Any], result: list[Any]) -> str:
	is_rtl = bool(getattr(frappe.utils, "is_rtl", lambda: False)())
	direction = "rtl" if is_rtl else "ltr"
	col_labels = []
	col_keys = []
	for col in columns:
		if isinstance(col, dict):
			col_labels.append(str(col.get("label") or col.get("fieldname") or ""))
			col_keys.append(col.get("fieldname"))
		else:
			parts = str(col).split(":")
			col_labels.append(parts[0])
			col_keys.append(parts[0])

	headers_html = "".join(f"<th>{html_lib.escape(lbl)}</th>" for lbl in col_labels)
	body_rows = []
	for row in result:
		cells = []
		if isinstance(row, dict):
			for key in col_keys:
				cells.append(f"<td>{html_lib.escape(str(row.get(key, '') or ''))}</td>")
		elif isinstance(row, (list, tuple)):
			for idx in range(len(col_labels)):
				val = row[idx] if idx < len(row) else ""
				cells.append(f"<td>{html_lib.escape(str(val or ''))}</td>")
		body_rows.append(f"<tr>{''.join(cells)}</tr>")

	return (
		f"<!DOCTYPE html><html dir='{direction}'><head><meta charset='utf-8'>"
		f"<style>body{{font-family:sans-serif;font-size:11px;}}"
		f"table{{border-collapse:collapse;width:100%;}}"
		f"th,td{{border:1px solid #ccc;padding:4px 6px;text-align:start;}}"
		f"th{{background:#f3f4f6;}}</style></head>"
		f"<body><h2>{html_lib.escape(report_name)}</h2>"
		f"<table><thead><tr>{headers_html}</tr></thead>"
		f"<tbody>{''.join(body_rows)}</tbody></table></body></html>"
	)


def run_and_export_report(
	report_name: str,
	filters: dict[str, Any] | None = None,
	export_format: str = "json",
	page: int = 1,
	page_size: int = 50,
) -> dict[str, Any]:
	"""Execute a permitted Frappe report and optionally generate XLSX or PDF export tickets."""
	ensure_report_access(report_name)
	from frappe.desk.query_report import run as run_query_report

	output = run_query_report(
		report_name,
		filters=filters or {},
		user=frappe.session.user,
	)
	columns = output.get("columns") or []
	rows = output.get("result") or []
	total_rows = len(rows)

	safe_page = max(1, page)
	safe_size = min(max(1, page_size), 500)
	start = (safe_page - 1) * safe_size
	paged_rows = rows[start : start + safe_size]

	response: dict[str, Any] = {
		"report_name": report_name,
		"columns": columns,
		"rows": paged_rows,
		"page": safe_page,
		"page_size": safe_size,
		"total_rows": total_rows,
		"has_more": (start + safe_size) < total_rows,
	}

	fmt = (export_format or "json").lower().strip()
	if fmt == "xlsx":
		from frappe.utils.xlsxutils import make_xlsx

		header_row = [
			(c.get("label") or c.get("fieldname")) if isinstance(c, dict) else str(c).split(":")[0]
			for c in columns
		]
		col_keys = [
			c.get("fieldname") if isinstance(c, dict) else None
			for c in columns
		]
		sheet_data = [header_row]
		for row in rows:
			if isinstance(row, dict):
				sheet_data.append([row.get(k, "") for k in col_keys])
			elif isinstance(row, (list, tuple)):
				sheet_data.append(list(row))

		xlsx_io = make_xlsx(sheet_data, report_name[:31])
		xlsx_bytes = xlsx_io.getvalue()
		safe_name = f"{frappe.scrub(report_name)}.xlsx"
		ticket_info = issue_bytes_ticket(
			xlsx_bytes,
			safe_name,
			"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
			frappe.session.user,
		)
		response["export"] = {"format": "xlsx", "filename": safe_name, **ticket_info}
	elif fmt == "pdf":
		from frappe.utils.pdf import get_pdf

		html_str = _render_report_html(report_name, columns, rows)
		pdf_bytes = get_pdf(html_str)
		safe_name = f"{frappe.scrub(report_name)}.pdf"
		ticket_info = issue_bytes_ticket(pdf_bytes, safe_name, "application/pdf", frappe.session.user)
		response["export"] = {"format": "pdf", "filename": safe_name, **ticket_info}
	elif fmt != "json":
		raise TransferError("invalid_export_format", f"Unsupported export_format '{export_format}'. Use json, xlsx, or pdf.")

	return response


def export_document_pdf(
	doctype: str,
	name: str,
	print_format: str | None = None,
	letterhead: str | None = None,
	no_letterhead: bool = False,
) -> dict[str, Any]:
	"""Render a permitted Frappe document to PDF and return a 5-minute single-actor ticket."""
	config = get_settings()
	ensure_print_access(
		doctype,
		name,
		print_format=print_format,
		allowed_print_formats=config.allowed_print_formats,
	)
	pdf_bytes = frappe.get_print(
		doctype,
		name,
		print_format=print_format,
		as_pdf=True,
		letterhead=letterhead,
		no_letterhead=1 if no_letterhead else 0,
	)
	if not isinstance(pdf_bytes, (bytes, bytearray)):
		from frappe.utils.pdf import get_pdf

		pdf_bytes = get_pdf(str(pdf_bytes))

	safe_name = f"{frappe.scrub(doctype)}_{frappe.scrub(str(name))}.pdf"
	ticket_info = issue_bytes_ticket(bytes(pdf_bytes), safe_name, "application/pdf", frappe.session.user)
	return {
		"doctype": doctype,
		"name": name,
		"print_format": print_format or "Standard",
		"filename": safe_name,
		"mime_type": "application/pdf",
		"size_bytes": len(pdf_bytes),
		**ticket_info,
	}
