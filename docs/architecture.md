# Architecture

`frappe_files_mcp` acts as a unified Streamable HTTP MCP facade over Frappe v16's native `frappe.mcp` subsystem.

## Request & Authentication Flow

1. **OAuth Protected Resource Discovery**:
   - Unauthenticated `POST` requests to `/api/method/frappe_files_mcp.mcp.gateway.endpoint` receive `HTTP 401` with:
     `WWW-Authenticate: Bearer resource_metadata="https://<origin>/.well-known/oauth-protected-resource"`
   - Authenticated requests must belong to a **System User** (Desk user) with MCP access; Website Users receive `HTTP 403`.
   - When `Enable Frappe Files MCP` is unchecked in **Frappe Files MCP Settings**, the endpoint returns `HTTP 404`.
2. **Unified Tool Registry**:
   - `tools/list` returns the 13 built-in tools from `frappe.mcp.tools.definitions()` plus the 8 `frappe_files_mcp` tools.
   - `tools/call` routes built-in tools to `frappe.mcp.tools.call()` and file/report tools to `frappe_files_mcp.mcp.attachments` / `exports`.

## ChatGPT `openai/fileParams` & Atomic Staging

- `upload_and_attach_files` and `create_document_with_files` declare `_meta["openai/fileParams"] = ["files"]`.
- Pydantic's `$defs` are flattened inline (`flatten_json_schema`) so ChatGPT clients receive a self-contained JSON Schema.
- `create_document_with_files` stages and validates **all** files into `private/frappe-files-mcp-staging` **before** inserting the target document, preventing orphan records if any download fails.

## 5-Minute Single-Actor Delivery Tickets

- `get_attachment`, `run_and_export_report`, and `export_document_pdf` issue opaque 32-byte URL-safe tokens stored in Redis (`frappe_files_mcp:ticket:<token>`) with a 300-second TTL bound to `frappe.session.user`.
- Clients can retrieve files either via MCP `resources/read` (`frappe-file://delivery/<token>`) or via authenticated `GET /api/method/frappe_files_mcp.mcp.gateway.download?ticket=<token>`.
- Any other user attempting to redeem the ticket receives `HTTP 403`.
