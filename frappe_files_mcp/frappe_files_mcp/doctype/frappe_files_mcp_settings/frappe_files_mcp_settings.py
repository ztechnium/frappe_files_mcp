# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

import json
import shutil

import frappe
from frappe import _
from frappe.model.document import Document

from frappe_files_mcp.mcp.config import get_mcp_endpoint_url


class FrappeFilesMCPSettings(Document):
	def onload(self):
		self.mcp_endpoint_url = get_mcp_endpoint_url()

	def validate(self):
		self._validate_positive_ints()
		self._validate_print_formats_json()
		self._validate_malware_scanner()

	def _validate_positive_ints(self):
		for fieldname, label in (
			("max_file_size_mb", "Max File Size (MB)"),
			("max_files_per_call", "Max Files Per Call"),
			("transfer_timeout_seconds", "Transfer Timeout (Seconds)"),
			("max_pdf_vision_pages", "Max PDF Vision Pages"),
		):
			value = self.get(fieldname)
			if value is not None and int(value) <= 0:
				frappe.throw(_("{0} must be a positive integer.").format(label))

	def _validate_print_formats_json(self):
		raw = (self.allowed_print_formats_json or "").strip()
		if not raw:
			return
		try:
			parsed = json.loads(raw)
		except ValueError as exc:
			frappe.throw(_("Allowed Print Formats must be valid JSON: {0}").format(exc))
		if not isinstance(parsed, dict) or not all(
			isinstance(k, str)
			and isinstance(v, list)
			and all(isinstance(item, str) for item in v)
			for k, v in parsed.items()
		):
			frappe.throw(
				_(
					"Allowed Print Formats JSON must map DocType strings to lists of Print Format strings."
				)
			)

	def _validate_malware_scanner(self):
		if not self.require_malware_scan:
			return
		if not (shutil.which("clamdscan") or shutil.which("clamscan")):
			frappe.throw(
				_(
					"Require Malware Scan is enabled, but neither 'clamdscan' nor 'clamscan' "
					"was found on PATH. Install ClamAV before enabling this option."
				)
			)
