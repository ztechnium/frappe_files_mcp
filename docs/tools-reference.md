# Tools Reference (21 Tools)

All 21 tools are exposed through `/api/method/frappe_files_mcp.mcp.gateway.endpoint`.

## 1. Frappe v16 Core Tools (13 Tools)

Loaded dynamically from `frappe.mcp.tools.registry()` and delegated to `frappe.mcp.tools.call()`:

1. `search_doctypes`
2. `get_doctype_schema`
3. `search_methods` *(System Manager only)*
4. `get_method_schema` *(System Manager only)*
5. `list_document_methods` *(System Manager only)*
6. `list_documents`
7. `get_document`
8. `count_documents`
9. `create_document`
10. `update_document`
11. `delete_document`
12. `call_method` *(System Manager only)*
13. `call_document_method` *(System Manager only)*

---

## 2. File Exchange & Report Export Tools (8 Tools)

### `get_file_capabilities`
Returns configured limits (`max_file_size_mb`, `max_files_per_call`, `transfer_timeout_seconds`), `allowed_mime_types`, `allowed_upload_hosts`, `native_chatgpt`, `pdf_vision_enabled`, and supported input/output modes.

### `list_attachments`
Lists private and public `File` records attached to any readable document.
- **Arguments**: `doctype` (str), `name` (str), `limit` (int, default 50), `cursor` (int, default 0)

### `get_attachment`
Reads a `File` record with Desk-parity permissions. Returns:
- Native MCP `image` content blocks for PNG/JPEG/WEBP/GIF and scanned PDFs (via `pdftoppm`).
- Pure-Python extracted text for PDF (`pypdf`), DOCX (`python-docx`), XLSX (`openpyxl`), CSV, TXT, and JSON.
- A 5-minute single-actor `download_url` and `resource_uri` (`frappe-file://delivery/<token>`).
- **Arguments**: `file_id` (str), `include_images` (bool, default `true`), `max_chars` (int, default 30000)

### `upload_and_attach_files`
Declares `_meta["openai/fileParams"] = ["files"]` with a flattened `Source` schema. Stages, validates, and privately attaches files to an existing document.
- **Arguments**: `doctype` (str), `name` (str), `files` (list of `FileSourceInput`), `fieldname` (str, optional `Attach`/`Attach Image`), `is_private` (0|1, default 1), `overwrite` (bool, default `false`)

### `create_document_with_files`
Declares `_meta["openai/fileParams"] = ["files"]`. Atomically stages and validates all files **before** inserting the document so failed downloads never leave orphan records.
- **Arguments**: `doctype` (str), `values` (object), `files` (list of `FileSourceInput`), `fieldname` (str, optional), `submit` (bool, default `false`), `is_private` (0|1, default 1)

### `list_reports`
Lists enabled Frappe Reports the current user has `report` permission to run.
- **Arguments**: `search` (str, optional), `module` (str, optional), `limit` (int, default 50)

### `run_and_export_report`
Runs any permitted Frappe Query or Script Report, returning paginated JSON rows plus an optional `.xlsx` or `.pdf` 5-minute single-actor download ticket.
- **Arguments**: `report_name` (str), `filters` (object, optional), `export_format` (`"json"` | `"xlsx"` | `"pdf"`), `page` (int, default 1), `page_size` (int, default 50)

### `export_document_pdf`
Renders any readable, printable Frappe document to PDF (respecting `validate_print_permission` and optional `Allowed Print Formats` JSON allowlist) and returns a 5-minute single-actor download ticket.
- **Arguments**: `doctype` (str), `name` (str), `print_format` (str, optional), `letterhead` (str, optional), `no_letterhead` (bool, default `false`)
