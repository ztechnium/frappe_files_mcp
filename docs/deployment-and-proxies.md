# Deployment, Proxies & Frappe Environment Guide

This guide covers the production reverse-proxy, CDN/WAF, OS package, and Frappe settings required for smooth MCP and ChatGPT file-exchange operation.

---

## 1. Nginx Reverse Proxy Configuration

Ensure your site's Nginx `server` block allows large payloads, long transfer budgets, clean `Authorization` forwarding, and TLS `X-Forwarded-Proto` headers:

```nginx
# Optional: redact ?ticket=... tokens from Nginx access logs
map $request_uri $loggable_request_uri {
    ~^(?<clean_path>[^?]+)\?.*ticket=  "${clean_path}?ticket=REDACTED";
    default                            $request_uri;
}

server {
    listen 443 ssl http2;
    server_name erp.example.com;

    # Allow base64 / multi-file uploads without 413 Request Entity Too Large
    client_max_body_size 50m;

    # Exceed the default 120s transfer_timeout_seconds budget
    proxy_read_timeout 150s;
    proxy_send_timeout 150s;

    location / {
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Authorization $http_authorization;
        proxy_pass http://frappe-bench-frappe;
    }
}
```

> **Why `X-Forwarded-Proto` matters:** `frappe_files_mcp` auto-derives `https://` origins for OAuth `WWW-Authenticate` challenges and download links from `X-Forwarded-Proto` and `Host`.

---

## 2. Cloudflare / WAF / CDN

If your Frappe site sits behind Cloudflare:

1. **SSL/TLS Mode**: Set to **Full (Strict)** so ChatGPT accepts the OAuth discovery and MCP endpoints.
2. **Bypass Edge Caching**: Create a Cache Rule to **Bypass Cache** for:
   - `/.well-known/oauth-protected-resource`
   - `/api/method/frappe_files_mcp.*`
3. **Prevent Bot Fight Mode / Managed WAF 403s**:
   - Bot Fight Mode or aggressive WAF rules can block ChatGPT's automated `POST` requests to `/api/method/frappe_files_mcp.mcp.gateway.endpoint` or `GET /.well-known/oauth-protected-resource` with `HTTP 403`.
   - Add a WAF Skip rule for those paths if you observe `403` responses in Cloudflare Security Events before requests reach Frappe.

---

## 3. Frappe Framework & Site Setup

1. **Enable MCP in System Settings**:
   - Go to **System Settings** → enable **Enable MCP**.
   - Ensure `disable_mcp_server` is **not** set to `1` in `site_config.json`.
2. **Verify OAuth Discovery & Challenge**:
   ```bash
   # Should return HTTP 200 JSON
   curl -i https://erp.example.com/.well-known/oauth-protected-resource

   # Unauthenticated POST should return HTTP 401 with WWW-Authenticate header
   curl -i -X POST https://erp.example.com/api/method/frappe_files_mcp.mcp.gateway.endpoint \
     -H "Content-Type: application/json" \
     -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'
   ```
3. **Image EXIF Stripping (`strip_exif_metadata_from_uploaded_images`)**:
   - Frappe's **System Settings → Strip EXIF Metadata from Uploaded Images** re-encodes JPEGs on save. If your workflow compares byte-exact JPEG hashes after `File.save()`, either disable this setting or rely on `MCP File Proof`'s `sha256` (which records the incoming staged digest before Frappe's `File` post-processing).
4. **API Discovery Cache (`after_migrate`)**:
   - `frappe_files_mcp` hooks `after_migrate` to synchronously run `frappe.api.discovery.build_cache()` so OAuth/MCP discovery stays up to date after migrations.
   - To rebuild manually at any time:
     ```bash
     bench --site <your-site> execute frappe.api.discovery.build_cache
     ```

---

## 4. Optional OS Packages & Upload Host Allowlist

- **Scanned PDF Vision (`poppler-utils`)**:
  ```bash
  sudo apt-get update && sudo apt-get install -y poppler-utils
  ```
  When `pdftoppm` is installed and **Enable Scanned PDF Vision** is checked, `get_attachment` renders up to `max_pdf_vision_pages` pages of scanned PDFs as PNG MCP `image` blocks. If `pdftoppm` is absent, `frappe_files_mcp` gracefully falls back to text extraction + download ticket without failing.

- **Malware Scanning (`ClamAV`)**:
  Only required if **Require Malware Scan (ClamAV)** is checked in **Frappe Files MCP Settings**:
  ```bash
  sudo apt-get install -y clamav clamav-daemon
  sudo systemctl enable --now clamav-daemon
  ```

- **ChatGPT Upload Host Allowlist**:
  Default `Allowed Upload Source Hosts`:
  ```text
  files.oaiusercontent.com
  *.oaiusercontent.com
  chatgpt.com
  cdn.openai.com
  oaisdmntprdenmarkeast.blob.core.windows.net
  ```
  If OpenAI routes uploads through additional regional Azure Blob hosts, add `*.blob.core.windows.net` (or the exact hostname reported in the hostname-only diagnostic error) to **Allowed Upload Source Hosts** in **Frappe Files MCP Settings**.
