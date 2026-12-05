# Security & Threat Model

## 1. SSRF Prevention (DNS-Pinned HTTPS Streaming)
- Only `https://` URLs without embedded `userinfo` (`user:pass@`) are accepted.
- Hostnames are checked against **Allowed Upload Source Hosts** using exact or `*.domain.tld` wildcard matching.
- Every DNS A/AAAA record returned by `socket.getaddrinfo()` is checked with `ipaddress` to reject loopback, private, link-local (including cloud metadata `169.254.169.254`), multicast, reserved, and IPv4-mapped IPv6 private addresses.
- `PinnedHTTPSConnection` connects directly to the validated public IP while preserving TLS SNI (`server_hostname`) and certificate verification, eliminating DNS rebinding TOCTOU windows.
- Redirects (max 3 hops) re-run scheme, allowlist, and DNS-pinning checks on every hop.

## 2. Zero-Leak Diagnostics
- When a download URL's host is not in **Allowed Upload Source Hosts**, the error message reports **only the hostname** (`Host 'example.org' is not in Allowed Upload Source Hosts`), never the full URL or signed query tokens.

## 3. Single-Actor 5-Minute Tickets
- Download tickets (`?ticket=<token>`) and MCP resource URIs (`frappe-file://delivery/<token>`) are stored in Redis with a 300-second TTL and bound to `frappe.session.user`.
- Attempting to redeem another user's ticket returns `HTTP 403`.
- Download responses include `Cache-Control: private, no-store` and `X-Content-Type-Options: nosniff`.

## 4. Desk-Parity Permissions & Private Storage
- All endpoints require an authenticated **System User** (Desk user).
- Document reads, attachments, creations, report runs, and print PDFs enforce Frappe's native `check_permission`, `has_permission`, `get_report_doc`, and `validate_print_permission`.
- Uploaded files default to `is_private=1` and are staged in `private/frappe-files-mcp-staging` (never in public directories).
