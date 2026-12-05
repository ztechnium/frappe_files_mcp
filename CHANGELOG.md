# Changelog

All notable changes to `frappe_files_mcp` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.1] - 2026-12-05

### Added
- `[tool.bench.frappe-dependencies]` (`frappe = ">=16.0.0,<17.0.0"`) in `pyproject.toml` for Frappe Cloud compatibility.
- Prepopulated `oaisdmntprdenmarkeast.blob.core.windows.net` in `Allowed Upload Source Hosts` defaults and support for comma- or newline-separated host lists.
- Updated `Frappe Files MCP Settings` field descriptions and JSON `Code` field for `Allowed Print Formats (Optional JSON)`.

## [1.0.0] - 2026-12-05

### Added
- Unified Streamable HTTP MCP gateway at `/api/method/frappe_files_mcp.mcp.gateway.endpoint` wrapping all 13 native `frappe.mcp.tools` plus 8 file and report tools.
- OAuth 2.0 Bearer `401` `WWW-Authenticate` discovery challenge, System User (`403`) guard, and enable/disable (`404`) toggle.
- `Frappe Files MCP Settings` Single DocType with live endpoint URL derivation and Desk **Copy MCP URL** action.
- `MCP File Proof` DocType recording SHA-256, original filename, MIME type, size, and source kind.
- SSRF-hardened DNS-pinned `PinnedHTTPSConnection`, wildcard host allowlists, magic-byte validation, optional ClamAV scanning, and daily staging cleanup scheduler.
- Bidirectional ChatGPT `openai/fileParams` support with flattened `$defs.Source` JSON schemas, base64 uploads, and Frappe `File` ID attachment with `file_*` misuse guard.
- Native MCP `image` vision blocks for images and scanned PDFs (via optional `pdftoppm`), plus pure-Python DOCX/XLSX/PDF/CSV/TXT/JSON extraction.
- `list_reports`, `run_and_export_report` (JSON/XLSX/PDF), `export_document_pdf`, MCP `resources/read` (`frappe-file://delivery/<token>`), and 5-minute single-actor authenticated `/download?ticket=...` endpoint.
- Production documentation covering Nginx, Cloudflare/WAF, Frappe System Settings, OAuth, `poppler-utils`, ClamAV, and ChatGPT CDN allowlists.
