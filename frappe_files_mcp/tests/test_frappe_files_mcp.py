# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure frappe & frappe_files_mcp are importable when run directly via unittest.
BENCH_APPS = Path(__file__).resolve().parents[3]
FRAPPE_PATH = BENCH_APPS / "frappe"
APP_ROOT = Path(__file__).resolve().parents[2]
for p in (str(APP_ROOT), str(FRAPPE_PATH)):
	if p not in sys.path:
		sys.path.insert(0, p)

import docx
import openpyxl
from PIL import Image
from pypdf import PdfWriter
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

import frappe
from frappe_files_mcp.mcp import attachments, config, contracts, exports, gateway, incoming, permissions


class FakeCache:
	def __init__(self):
		self.store: dict[str, object] = {}

	def set_value(self, key: str, val: object, expires_in_sec: int | None = None):
		self.store[key] = val

	def get_value(self, key: str):
		return self.store.get(key)

	def hget(self, key: str, name: str, generator=None):
		return {}


def _make_png_bytes() -> bytes:
	buf = io.BytesIO()
	img = Image.new("RGB", (4, 4), color=(10, 120, 200))
	img.save(buf, format="PNG")
	return buf.getvalue()


def _make_pdf_bytes() -> bytes:
	writer = PdfWriter()
	writer.add_blank_page(width=72, height=72)
	buf = io.BytesIO()
	writer.write(buf)
	return buf.getvalue()


def _make_docx_bytes(text: str = "Hello DOCX World") -> bytes:
	d = docx.Document()
	d.add_paragraph(text)
	buf = io.BytesIO()
	d.save(buf)
	return buf.getvalue()


def _make_xlsx_bytes() -> bytes:
	wb = openpyxl.Workbook()
	ws = wb.active
	ws.title = "Summary"
	ws.append(["Item", "Qty"])
	ws.append(["Widget", 42])
	buf = io.BytesIO()
	wb.save(buf)
	return buf.getvalue()


class TestFrappeFilesMCP(unittest.TestCase):
	def setUp(self):
		self.tmpdir = tempfile.TemporaryDirectory()
		self.fake_cache = FakeCache()
		frappe.local.session = frappe._dict(
			{"user": "alice@example.com", "data": frappe._dict({"user_type": "System User"})}
		)
		frappe.local.form_dict = frappe._dict()
		frappe.local.response = frappe._dict({"docs": []})
		frappe.local.site_path = self.tmpdir.name
		frappe.conf = frappe._dict({})

		self._orig_cache = getattr(frappe, "cache", None)
		frappe.cache = self.fake_cache

		self._orig_get_site_path = frappe.get_site_path
		frappe.get_site_path = lambda *parts: str(Path(self.tmpdir.name).joinpath(*parts))

		self._orig_get_roles = frappe.get_roles
		frappe.get_roles = lambda user=None: ["System Manager", "Desk User"]

		self._orig_db = getattr(frappe, "db", None)
		frappe.db = MagicMock()
		frappe.db.exists.return_value = False

		self._orig_get_url = frappe.utils.get_url
		frappe.utils.get_url = lambda *a, **kw: "https://erp.example.com"

	def tearDown(self):
		frappe.cache = self._orig_cache
		frappe.get_site_path = self._orig_get_site_path
		frappe.get_roles = self._orig_get_roles
		frappe.db = self._orig_db
		frappe.utils.get_url = self._orig_get_url
		frappe.local.request = None
		self.tmpdir.cleanup()

	def _build_request(
		self,
		body: dict | None = None,
		method: str = "POST",
		headers: dict[str, str] | None = None,
	) -> Request:
		raw = json.dumps(body or {}).encode("utf-8")
		builder = EnvironBuilder(
			method=method,
			path=config.ENDPOINT_PATH,
			data=raw,
			content_type="application/json",
			headers={
				"Host": "erp.example.com",
				"X-Forwarded-Proto": "https",
				**(headers or {}),
			},
		)
		req = Request(builder.get_environ())
		frappe.local.request = req
		return req

	# 1. Unified tools/list & flattened schema & openai/fileParams
	def test_tools_list_includes_13_core_and_8_file_tools(self):
		fake_core = [{"name": f"core_tool_{i}", "inputSchema": {"type": "object"}} for i in range(13)]
		with patch.object(gateway, "core_tool_definitions", return_value=fake_core):
			defs = gateway.all_tool_definitions()

		self.assertEqual(len(defs), 21)
		by_name = {d["name"]: d for d in defs}
		for tool_name in (
			"get_file_capabilities",
			"list_attachments",
			"get_attachment",
			"upload_and_attach_files",
			"create_document_with_files",
			"list_reports",
			"run_and_export_report",
			"export_document_pdf",
		):
			self.assertIn(tool_name, by_name)

		for file_tool in ("upload_and_attach_files", "create_document_with_files"):
			defn = by_name[file_tool]
			self.assertEqual(defn.get("_meta", {}).get("openai/fileParams"), ["files"])
			schema_text = json.dumps(defn["inputSchema"])
			self.assertNotIn("$defs", schema_text)
			self.assertNotIn("$ref", schema_text)

	# 2. Core tool delegation
	def test_core_tool_delegates_to_frappe_mcp_tools_call(self):
		self._build_request(
			{
				"jsonrpc": "2.0",
				"id": 1,
				"method": "tools/call",
				"params": {"name": "search_doctypes", "arguments": {"query": "User"}},
			}
		)
		expected = {"content": [{"type": "text", "text": "{}"}], "isError": False}
		with patch.object(gateway, "call_core_tool", return_value=expected) as mock_call:
			resp = gateway.endpoint()

		self.assertEqual(resp.status_code, 200)
		mock_call.assert_called_once_with({"name": "search_doctypes", "arguments": {"query": "User"}})
		body = json.loads(resp.get_data(as_text=True))
		self.assertEqual(body["result"], expected)

	# 3. OAuth 401 WWW-Authenticate, 403 non-Desk, 404 disabled
	def test_oauth_401_403_and_404_guards(self):
		# 401 when Guest
		frappe.local.session.user = "Guest"
		self._build_request({"jsonrpc": "2.0", "id": 1, "method": "ping"})
		resp_401 = gateway.endpoint()
		self.assertEqual(resp_401.status_code, 401)
		self.assertIn(
			'resource_metadata="https://erp.example.com/.well-known/oauth-protected-resource"',
			resp_401.headers.get("WWW-Authenticate", ""),
		)

		# 403 when non-Desk / Website User
		frappe.local.session.user = "web@example.com"
		frappe.local.session.data = frappe._dict({"user_type": "Website User"})
		resp_403 = gateway.endpoint()
		self.assertEqual(resp_403.status_code, 403)

		# 404 when disabled
		frappe.local.session.user = "alice@example.com"
		frappe.local.session.data = frappe._dict({"user_type": "System User"})
		frappe.conf = frappe._dict({"frappe_files_mcp": {"enabled": 0}})
		resp_404 = gateway.endpoint()
		self.assertEqual(resp_404.status_code, 404)

	# 4. SSRF DNS pinning, PinnedHTTPSConnection context manager, wildcards, hostname-only errors
	def test_ssrf_and_wildcard_allowlist_and_pinned_context_manager(self):
		self.assertTrue(incoming.matches_host_pattern("files.oaiusercontent.com", "*.oaiusercontent.com"))
		self.assertTrue(incoming.matches_host_pattern("sub.files.oaiusercontent.com", "*.oaiusercontent.com"))
		self.assertFalse(incoming.matches_host_pattern("oaiusercontent.com", "*.oaiusercontent.com"))
		self.assertFalse(incoming.matches_host_pattern("evil-oaiusercontent.com", "*.oaiusercontent.com"))

		self.assertFalse(incoming.is_public_ip("127.0.0.1"))
		self.assertFalse(incoming.is_public_ip("10.0.0.5"))
		self.assertFalse(incoming.is_public_ip("169.254.169.254"))
		self.assertFalse(incoming.is_public_ip("::ffff:127.0.0.1"))
		self.assertTrue(incoming.is_public_ip("8.8.8.8"))

		cfg = config.get_settings()
		self.assertIn("oaisdmntprdenmarkeast.blob.core.windows.net", cfg.allowed_upload_hosts)
		self.assertEqual(
			config._split_lines("a.example.com, b.example.com\nc.example.com", ()),
			("a.example.com", "b.example.com", "c.example.com"),
		)
		# Hostname-only diagnostic error (must not leak secret token in query string)
		with self.assertRaises(contracts.TransferError) as ctx:
			incoming.download_source_to_staging(
				"https://untrusted.example.org/file?token=SUPER_SECRET_TOKEN",
				"test.pdf",
				"application/pdf",
				cfg,
			)
		self.assertEqual(ctx.exception.code, "host_not_allowed")
		self.assertIn("untrusted.example.org", str(ctx.exception))
		self.assertNotIn("SUPER_SECRET_TOKEN", str(ctx.exception))

		# PinnedHTTPSConnection supports `with` context manager
		conn = incoming.PinnedHTTPSConnection("files.oaiusercontent.com", "93.184.216.34")
		with patch.object(conn, "close") as mock_close:
			with conn as entered:
				self.assertIs(entered, conn)
			mock_close.assert_called_once()

		# Private DNS resolution blocked
		with patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.1.2.3", 443))]):
			with self.assertRaises(contracts.TransferError) as ssrf_ctx:
				incoming.resolve_and_pin_host("files.oaiusercontent.com")
			self.assertEqual(ssrf_ctx.exception.code, "ssrf_blocked")

	# 5. OpenAI file_* ID misuse guard
	def test_openai_file_id_misuse_guard(self):
		cfg = config.get_settings()
		with self.assertRaises(contracts.TransferError) as ctx:
			incoming.stage_erp_file_id("file_abc123openai", cfg)
		self.assertEqual(ctx.exception.code, "openai_file_id_misuse")

	# 6. Native MCP image vision + DOCX/XLSX/PDF extraction + scanned PDF pdftoppm fallback
	def test_get_attachment_vision_and_extractors(self):
		png_bytes = _make_png_bytes()
		docx_bytes = _make_docx_bytes("Contract Clause 42")
		xlsx_bytes = _make_xlsx_bytes()
		pdf_bytes = _make_pdf_bytes()

		def _fake_file_doc(name, fname, content):
			doc = MagicMock()
			doc.name = name
			doc.file_name = fname
			doc.is_private = 1
			doc.attached_to_doctype = "ToDo"
			doc.attached_to_name = "TODO-001"
			doc.get_content.return_value = content
			return doc

		frappe.db.exists.return_value = True
		with patch.object(permissions, "ensure_file_read", return_value=None):
			# PNG vision block
			with patch.object(frappe, "get_doc", return_value=_fake_file_doc("F-PNG", "photo.png", png_bytes)):
				res = attachments.get_attachment("F-PNG")
			self.assertEqual(len(res.content), 1)
			self.assertEqual(res.content[0]["type"], "image")
			self.assertEqual(res.content[0]["mimeType"], "image/png")
			self.assertEqual(base64.b64decode(res.content[0]["data"]), png_bytes)

			# DOCX extraction
			with patch.object(frappe, "get_doc", return_value=_fake_file_doc("F-DOCX", "terms.docx", docx_bytes)):
				res = attachments.get_attachment("F-DOCX")
			self.assertIn("Contract Clause 42", res.value["extracted_text"])

			# XLSX extraction
			with patch.object(frappe, "get_doc", return_value=_fake_file_doc("F-XLSX", "sheet.xlsx", xlsx_bytes)):
				res = attachments.get_attachment("F-XLSX")
			self.assertIn("Widget | 42", res.value["extracted_text"])

			# Scanned PDF pdftoppm vision fallback
			with patch.object(frappe, "get_doc", return_value=_fake_file_doc("F-PDF", "scan.pdf", pdf_bytes)):
				res = attachments.get_attachment("F-PDF")
			self.assertGreaterEqual(res.value["image_count"], 1)
			self.assertEqual(res.content[0]["type"], "image")
			self.assertEqual(res.content[0]["mimeType"], "image/png")

	# 7. Atomic create_document_with_files (failed stage leaves zero orphan documents)
	def test_create_document_with_files_atomic_staging(self):
		with patch.object(attachments, "ensure_doc_create", return_value=None):
			with patch.object(frappe, "get_doc") as mock_get_doc:
				with self.assertRaises(contracts.TransferError):
					attachments.create_document_with_files(
						doctype="ToDo",
						values={"description": "Should not insert"},
						files=[{"download_url": "https://evil.example.org/a.pdf", "filename": "a.pdf"}],
					)
				mock_get_doc.assert_not_called()

	# 8. Single-actor 5-minute ticket enforcement & download endpoint
	def test_single_actor_download_ticket_enforcement(self):
		ticket = exports.issue_bytes_ticket(b"hello-report", "report.csv", "text/csv", "alice@example.com")
		token = ticket["ticket"]
		self.assertEqual(ticket["expires_in_seconds"], 300)
		self.assertTrue(ticket["resource_uri"].startswith("frappe-file://delivery/"))

		# Alice can download
		self._build_request(method="GET")
		resp_ok = gateway.download(ticket=token)
		self.assertEqual(resp_ok.status_code, 200)
		self.assertEqual(resp_ok.get_data(), b"hello-report")

		# Bob is denied (403)
		frappe.local.session.user = "bob@example.com"
		resp_bob = gateway.download(ticket=token)
		self.assertEqual(resp_bob.status_code, 403)

	# 9. Report & Document PDF export
	def test_report_and_document_pdf_exports(self):
		fake_qr = types.ModuleType("frappe.desk.query_report")
		fake_qr.run = lambda report_name, filters=None, user=None: {
			"columns": [{"label": "Name", "fieldname": "name"}],
			"result": [{"name": "ROW-1"}],
		}
		fake_qr.get_report_doc = lambda name: frappe._dict({"name": name, "ref_doctype": "ToDo", "disabled": 0})

		with (
			patch.dict(sys.modules, {"frappe.desk.query_report": fake_qr}),
			patch.object(exports, "ensure_report_access", return_value=None),
			patch("frappe.get_system_settings", return_value="yyyy-mm-dd"),
			patch("frappe.utils.pdf.get_pdf", return_value=b"%PDF-1.4 mock"),
		):
			res_xlsx = exports.run_and_export_report("Test Report", export_format="xlsx")
			self.assertEqual(res_xlsx["total_rows"], 1)
			self.assertEqual(res_xlsx["export"]["format"], "xlsx")
			self.assertIn("download_url", res_xlsx["export"])

			res_pdf = exports.run_and_export_report("Test Report", export_format="pdf")
			self.assertEqual(res_pdf["export"]["format"], "pdf")

		with (
			patch.object(exports, "ensure_print_access", return_value=None),
			patch.object(frappe, "get_print", return_value=b"%PDF-1.4 doc"),
		):
			doc_pdf = exports.export_document_pdf("ToDo", "TODO-1")
			self.assertEqual(doc_pdf["mime_type"], "application/pdf")
			self.assertEqual(doc_pdf["size_bytes"], len(b"%PDF-1.4 doc"))

	# 10. MCP resources/read for delivery URIs & upload_and_attach_files base64
	def test_resources_read_and_upload_base64(self):
		ticket = exports.issue_bytes_ticket(b"resource-bytes", "note.txt", "text/plain", "alice@example.com")
		self._build_request(
			{
				"jsonrpc": "2.0",
				"id": 9,
				"method": "resources/read",
				"params": {"uri": ticket["resource_uri"]},
			}
		)
		resp = gateway.endpoint()
		self.assertEqual(resp.status_code, 200)
		data = json.loads(resp.get_data(as_text=True))
		self.assertEqual(data["result"]["contents"][0]["text"], "resource-bytes")

		fake_doc = MagicMock()
		fake_doc.docstatus = 0
		fake_file_doc = MagicMock()
		fake_file_doc.name = "FILE-001"
		fake_file_doc.file_name = "hello.txt"
		fake_file_doc.file_url = "/private/files/hello.txt"
		fake_file_doc.is_private = 1

		with (
			patch.object(attachments, "ensure_doc_attach", return_value=fake_doc),
			patch.object(frappe, "get_doc", return_value=fake_file_doc),
		):
			res = attachments.upload_and_attach_files(
				doctype="ToDo",
				name="TODO-1",
				files=[
					{
						"filename": "hello.txt",
						"mime_type": "text/plain",
						"content_base64": base64.b64encode(b"hello world").decode("ascii"),
					}
				],
			)
		self.assertEqual(res["count"], 1)
		self.assertEqual(res["attached"][0]["file_id"], "FILE-001")
		self.assertTrue(res["attached"][0]["is_private"])


if __name__ == "__main__":
	unittest.main()
