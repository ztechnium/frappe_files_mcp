# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import frappe
from frappe import _
from frappe.mcp import access as mcp_access
from frappe.permissions import SYSTEM_USER_ROLE

from frappe_files_mcp.mcp.contracts import TransferError


def ensure_desk_user() -> str:
	"""Verify the current session belongs to an authenticated Desk/MCP user."""
	user = getattr(getattr(frappe, "session", None), "user", "Guest")
	if not user or user == "Guest":
		raise frappe.AuthenticationError(_("Authentication required"))

	user_type = None
	session_data = getattr(frappe.session, "data", None)
	if isinstance(session_data, dict):
		user_type = session_data.get("user_type")
	elif session_data is not None:
		user_type = getattr(session_data, "user_type", None)

	roles = set(frappe.get_roles(user))
	if user_type and user_type != "System User":
		raise frappe.PermissionError(_("Only System Users (Desk users) may access Frappe Files MCP"))
	if not mcp_access.allows(roles) and SYSTEM_USER_ROLE not in roles:
		raise frappe.PermissionError(_("Your roles do not allow MCP access"))
	return user


def ensure_doc_read(doctype: str, name: str):
	"""Load a document and verify Desk-parity read permission."""
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("read")
	return doc


def ensure_doc_create(doctype: str) -> None:
	"""Verify Desk-parity create permission for the target DocType."""
	if not frappe.has_permission(doctype, ptype="create"):
		raise frappe.PermissionError(_("Insufficient permission to create {0}").format(doctype))


def ensure_doc_attach(
	doctype: str,
	name: str,
	fieldname: str | None = None,
	overwrite: bool = False,
):
	"""Verify Desk-parity permission to attach files (and optionally bind a field) on a document."""
	doc = frappe.get_doc(doctype, name)
	doc.check_permission("write")

	if fieldname:
		meta = frappe.get_meta(doctype)
		df = meta.get_field(fieldname)
		if not df:
			raise TransferError(
				"invalid_field",
				f"Field '{fieldname}' does not exist on DocType '{doctype}'.",
			)
		if df.fieldtype not in ("Attach", "Attach Image"):
			raise TransferError(
				"invalid_field_type",
				f"Field '{fieldname}' on '{doctype}' must be Attach or Attach Image (got '{df.fieldtype}').",
			)
		if doc.docstatus == 1 and not df.allow_on_submit:
			raise TransferError(
				"submitted_document",
				f"Field '{fieldname}' on submitted '{doctype}' does not have Allow on Submit enabled.",
			)
		if doc.get(fieldname) and not overwrite:
			raise TransferError(
				"field_already_populated",
				f"Field '{fieldname}' on '{doctype}' '{name}' already has a file. Pass overwrite=true to replace it.",
			)
	elif doc.docstatus == 1:
		# Submitted documents allow attachments only if user has submit/write permission (checked above).
		pass

	return doc


def ensure_file_read(file_doc) -> None:
	"""Verify Desk-parity read access to a File record and its parent document."""
	if file_doc.attached_to_doctype and file_doc.attached_to_name:
		ensure_doc_read(file_doc.attached_to_doctype, file_doc.attached_to_name)
	else:
		file_doc.check_permission("read")


def ensure_report_access(report_name: str):
	"""Verify Desk-parity report access using Frappe's query_report permission check."""
	from frappe.desk.query_report import get_report_doc

	report_doc = get_report_doc(report_name)
	if getattr(report_doc, "disabled", 0):
		raise frappe.PermissionError(_("Report {0} is disabled").format(report_name))
	if not frappe.has_permission(report_doc.ref_doctype, "report"):
		raise frappe.PermissionError(
			_("Insufficient permission to run report {0}").format(report_name)
		)
	return report_doc


def ensure_print_access(
	doctype: str,
	name: str,
	print_format: str | None = None,
	allowed_print_formats: dict[str, list[str]] | None = None,
):
	"""Verify Desk-parity print permission and optional Print Format allowlist."""
	doc = ensure_doc_read(doctype, name)
	from frappe.www.printview import validate_print_permission

	validate_print_permission(doc)

	if allowed_print_formats and doctype in allowed_print_formats:
		allowed = allowed_print_formats[doctype]
		chosen = print_format or "Standard"
		if chosen not in allowed:
			raise TransferError(
				"print_format_not_allowed",
				f"Print Format '{chosen}' is not in the configured allowlist for '{doctype}'.",
			)
	return doc
