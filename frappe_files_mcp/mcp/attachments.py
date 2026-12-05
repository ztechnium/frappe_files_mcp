# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import base64
import hashlib
import io
import mimetypes
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import frappe
from frappe.mcp.tools import ToolResult

from frappe_files_mcp.mcp.config import get_settings
from frappe_files_mcp.mcp.contracts import StagedFile, TransferError
from frappe_files_mcp.mcp.exports import issue_file_ticket
from frappe_files_mcp.mcp.incoming import cleanup_staged_files, stage_file_inputs
from frappe_files_mcp.mcp.permissions import (
	ensure_doc_attach,
	ensure_doc_create,
	ensure_doc_read,
	ensure_file_read,
)


def get_file_capabilities() -> dict[str, Any]:
	"""Advertise file transfer limits, allowed MIME types, and ChatGPT capabilities."""
	config = get_settings()
	return {
		"enabled": config.enabled,
		"native_chatgpt": "configured" if config.allowed_upload_hosts else "unconfigured",
		"max_file_size_mb": config.max_file_size_mb,
		"max_files_per_call": config.max_files_per_call,
		"transfer_timeout_seconds": config.transfer_timeout_seconds,
		"allowed_upload_hosts": list(config.allowed_upload_hosts),
		"allowed_mime_types": list(config.allowed_mime_types),
		"require_malware_scan": config.require_malware_scan,
		"pdf_vision_enabled": config.enable_pdf_vision and bool(shutil.which("pdftoppm")),
		"max_pdf_vision_pages": config.max_pdf_vision_pages,
		"input_modes": ["openai_file_param", "base64", "erp_file_id"],
		"output_modes": [
			"mcp_image_vision",
			"extracted_text",
			"resource_link",
			"authenticated_download_ticket",
		],
	}


def list_attachments(
	doctype: str,
	name: str,
	limit: int = 50,
	cursor: int = 0,
) -> dict[str, Any]:
	"""List private and public File attachments on a readable Frappe document."""
	ensure_doc_read(doctype, name)
	safe_limit = min(max(1, limit), 200)
	safe_cursor = max(0, cursor)

	files = frappe.get_all(
		"File",
		fields=[
			"name",
			"file_name",
			"file_url",
			"is_private",
			"file_size",
			"attached_to_field",
			"creation",
			"modified",
			"owner",
		],
		filters={
			"attached_to_doctype": doctype,
			"attached_to_name": name,
		},
		order_by="creation desc",
		start=safe_cursor,
		page_length=safe_limit + 1,
	)

	has_more = len(files) > safe_limit
	items = files[:safe_limit]

	file_names = [item["name"] for item in items]
	proof_map: dict[str, dict[str, Any]] = {}
	if file_names and frappe.db.exists("DocType", "MCP File Proof"):
		proofs = frappe.get_all(
			"MCP File Proof",
			fields=["file", "sha256", "mime_type", "source_kind", "original_filename"],
			filters={"file": ["in", file_names]},
		)
		proof_map = {p["file"]: p for p in proofs}

	enriched = []
	for item in items:
		mime_guess = mimetypes.guess_type(item.get("file_name") or "")[0] or "application/octet-stream"
		proof = proof_map.get(item["name"], {})
		enriched.append(
			{
				"file_id": item["name"],
				"file_name": item.get("file_name"),
				"is_private": bool(item.get("is_private")),
				"file_size": item.get("file_size"),
				"attached_to_field": item.get("attached_to_field"),
				"mime_type": proof.get("mime_type") or mime_guess,
				"sha256": proof.get("sha256"),
				"source_kind": proof.get("source_kind"),
				"creation": str(item.get("creation")),
			}
		)

	return {
		"doctype": doctype,
		"name": name,
		"attachments": enriched,
		"count": len(enriched),
		"next_cursor": (safe_cursor + safe_limit) if has_more else None,
	}


def _extract_pdf(raw: bytes, max_pages: int, enable_vision: bool, include_images: bool) -> tuple[str, list[dict[str, str]]]:
	from pypdf import PdfReader

	reader = PdfReader(io.BytesIO(raw))
	parts = []
	for idx, page in enumerate(reader.pages):
		text = (page.extract_text() or "").strip()
		if text:
			parts.append(f"--- Page {idx + 1} ---\n{text}")
	extracted = "\n\n".join(parts)

	image_blocks: list[dict[str, str]] = []
	if len(extracted.strip()) < 40 and enable_vision and include_images and shutil.which("pdftoppm"):
		with tempfile.TemporaryDirectory() as tmpdir:
			pdf_path = Path(tmpdir) / "doc.pdf"
			pdf_path.write_bytes(raw)
			out_prefix = Path(tmpdir) / "page"
			subprocess.run(
				[
					"pdftoppm",
					"-png",
					"-r",
					"150",
					"-f",
					"1",
					"-l",
					str(max_pages),
					str(pdf_path),
					str(out_prefix),
				],
				capture_output=True,
				timeout=60,
				check=False,
			)
			for png in sorted(Path(tmpdir).glob("page-*.png"))[:max_pages]:
				image_blocks.append(
					{
						"type": "image",
						"data": base64.b64encode(png.read_bytes()).decode("ascii"),
						"mimeType": "image/png",
					}
				)
	return extracted, image_blocks


def _extract_docx(raw: bytes) -> str:
	import docx

	doc = docx.Document(io.BytesIO(raw))
	lines = [p.text for p in doc.paragraphs if p.text.strip()]
	for table in doc.tables:
		for row in table.rows:
			cells = [cell.text.strip() for cell in row.cells]
			if any(cells):
				lines.append(" | ".join(cells))
	return "\n".join(lines)


def _extract_xlsx(raw: bytes) -> str:
	import openpyxl

	wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
	sections = []
	try:
		for sheet_name in wb.sheetnames:
			ws = wb[sheet_name]
			rows_out = []
			for row in ws.iter_rows(values_only=True):
				if any(cell is not None for cell in row):
					rows_out.append(" | ".join("" if cell is None else str(cell) for cell in row))
			if rows_out:
				sections.append(f"=== Sheet: {sheet_name} ===\n" + "\n".join(rows_out))
	finally:
		wb.close()
	return "\n\n".join(sections)


def get_attachment(
	file_id: str,
	include_images: bool = True,
	max_chars: int = 30000,
) -> ToolResult:
	"""Read a private/public Frappe File, returning vision blocks, extracted text, and a 5-min ticket."""
	config = get_settings()
	if not frappe.db.exists("File", file_id):
		raise TransferError("file_not_found", f"File '{file_id}' was not found.")

	file_doc = frappe.get_doc("File", file_id)
	ensure_file_read(file_doc)
	content = file_doc.get_content()
	raw = content if isinstance(content, bytes) else str(content).encode("utf-8")

	mime_type = (
		mimetypes.guess_type(file_doc.file_name or "")[0]
		or "application/octet-stream"
	).lower()
	ticket_info = issue_file_ticket(file_doc, frappe.session.user)

	image_blocks: list[dict[str, str]] = []
	extracted_text = ""

	if mime_type in ("image/png", "image/jpeg", "image/webp", "image/gif"):
		if include_images:
			image_blocks.append(
				{
					"type": "image",
					"data": base64.b64encode(raw).decode("ascii"),
					"mimeType": mime_type,
				}
			)
	elif mime_type == "application/pdf":
		extracted_text, image_blocks = _extract_pdf(
			raw,
			max_pages=config.max_pdf_vision_pages,
			enable_vision=config.enable_pdf_vision,
			include_images=include_images,
		)
	elif mime_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
		extracted_text = _extract_docx(raw)
	elif mime_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
		extracted_text = _extract_xlsx(raw)
	elif mime_type.startswith("text/") or mime_type == "application/json":
		extracted_text = raw.decode("utf-8", errors="replace")

	safe_max = max(500, min(max_chars, 100000))
	truncated = len(extracted_text) > safe_max
	if truncated:
		extracted_text = extracted_text[:safe_max]

	payload = {
		"file_id": file_doc.name,
		"file_name": file_doc.file_name,
		"mime_type": mime_type,
		"size_bytes": len(raw),
		"sha256": hashlib.sha256(raw).hexdigest(),
		"is_private": bool(file_doc.is_private),
		"extracted_text": extracted_text,
		"truncated": truncated,
		"image_count": len(image_blocks),
		**ticket_info,
	}
	return ToolResult(value=payload, content=tuple(image_blocks))


def _persist_staged_file(
	staged: StagedFile,
	doctype: str,
	name: str,
	fieldname: str | None,
	is_private: int,
) -> dict[str, Any]:
	if staged.existing_file_name:
		existing = frappe.get_doc("File", staged.existing_file_name)
		content = existing.get_content()
		raw = content if isinstance(content, bytes) else str(content).encode("utf-8")
	else:
		raw = Path(staged.staging_path).read_bytes()

	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": staged.filename,
			"attached_to_doctype": doctype,
			"attached_to_name": name,
			"attached_to_field": fieldname,
			"is_private": 1 if is_private else 0,
			"content": raw,
		}
	)
	file_doc.save()

	if frappe.db.exists("DocType", "MCP File Proof"):
		proof = frappe.get_doc(
			{
				"doctype": "MCP File Proof",
				"file": file_doc.name,
				"attached_to_doctype": doctype,
				"attached_to_name": name,
				"original_filename": staged.filename,
				"mime_type": staged.mime_type,
				"size_bytes": staged.size_bytes,
				"sha256": staged.sha256,
				"source_kind": staged.source_kind,
				"uploaded_by": frappe.session.user,
			}
		)
		proof.insert(ignore_permissions=True)

	return {
		"file_id": file_doc.name,
		"file_name": file_doc.file_name,
		"file_url": file_doc.file_url,
		"is_private": bool(file_doc.is_private),
		"mime_type": staged.mime_type,
		"size_bytes": staged.size_bytes,
		"sha256": staged.sha256,
		"source_kind": staged.source_kind,
	}


def upload_and_attach_files(
	doctype: str,
	name: str,
	files: list[dict[str, Any]],
	fieldname: str | None = None,
	is_private: int = 1,
	overwrite: bool = False,
) -> dict[str, Any]:
	"""Validate, stage, and privately attach one or more files to an existing document."""
	config = get_settings()
	doc = ensure_doc_attach(doctype, name, fieldname=fieldname, overwrite=overwrite)
	staged = stage_file_inputs(files, config)

	attached = []
	try:
		for idx, item in enumerate(staged):
			bind_field = fieldname if idx == 0 else None
			info = _persist_staged_file(item, doctype, name, bind_field, is_private)
			attached.append(info)
			if bind_field:
				doc.set(bind_field, info["file_url"])
				doc.save()
	finally:
		cleanup_staged_files(staged)

	return {
		"doctype": doctype,
		"name": name,
		"attached": attached,
		"count": len(attached),
	}


def create_document_with_files(
	doctype: str,
	values: dict[str, Any],
	files: list[dict[str, Any]],
	fieldname: str | None = None,
	submit: bool = False,
	is_private: int = 1,
) -> dict[str, Any]:
	"""Atomically stage files first, then create a document and attach them."""
	config = get_settings()
	ensure_doc_create(doctype)

	if fieldname:
		meta = frappe.get_meta(doctype)
		df = meta.get_field(fieldname)
		if not df or df.fieldtype not in ("Attach", "Attach Image"):
			raise TransferError(
				"invalid_field",
				f"Field '{fieldname}' on '{doctype}' must be an Attach or Attach Image field.",
			)

	# Stage and validate all files BEFORE inserting the document so failed downloads leave no orphans.
	staged = stage_file_inputs(files, config)
	try:
		doc = frappe.get_doc({"doctype": doctype, **(values or {})})
		doc.insert()

		attached = []
		for idx, item in enumerate(staged):
			bind_field = fieldname if idx == 0 else None
			info = _persist_staged_file(item, doctype, doc.name, bind_field, is_private)
			attached.append(info)
			if bind_field:
				doc.set(bind_field, info["file_url"])
				doc.save()

		if submit:
			doc.submit()
	finally:
		cleanup_staged_files(staged)

	return {
		"doctype": doctype,
		"name": doc.name,
		"docstatus": doc.docstatus,
		"attached": attached,
		"count": len(attached),
	}
