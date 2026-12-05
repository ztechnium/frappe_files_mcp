# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import base64
import binascii
import fnmatch
import hashlib
import http.client
import ipaddress
import mimetypes
import os
import shutil
import socket
import ssl
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import frappe

from frappe_files_mcp.mcp.config import STAGING_SUBDIR, RuntimeConfig
from frappe_files_mcp.mcp.contracts import FileSourceInput, StagedFile, TransferError

MAX_REDIRECTS = 3
CHUNK_SIZE = 65536


def matches_host_pattern(hostname: str, pattern: str) -> bool:
	"""Match a hostname against an exact host or wildcard (*.example.com) pattern."""
	host = hostname.strip().lower().rstrip(".")
	pat = pattern.strip().lower().rstrip(".")
	if not host or not pat:
		return False
	if pat.startswith("*."):
		suffix = pat[1:]  # '.example.com'
		return host.endswith(suffix) and len(host) > len(suffix)
	return fnmatch.fnmatchcase(host, pat)


def is_host_allowed(hostname: str, allowed_hosts: tuple[str, ...]) -> bool:
	return any(matches_host_pattern(hostname, pat) for pat in allowed_hosts)


def is_public_ip(ip_str: str) -> bool:
	"""Return True only if ip_str is a globally routable public IP address."""
	try:
		addr = ipaddress.ip_address(ip_str)
	except ValueError:
		return False
	if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
		addr = addr.ipv4_mapped
	return addr.is_global and not (
		addr.is_private
		or addr.is_loopback
		or addr.is_link_local
		or addr.is_multicast
		or addr.is_reserved
		or addr.is_unspecified
	)


def resolve_and_pin_host(hostname: str, port: int = 443) -> str:
	"""Resolve hostname via DNS and verify every returned IP is public."""
	try:
		infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
	except socket.gaierror as exc:
		raise TransferError(
			"dns_resolution_failed",
			f"Could not resolve host '{hostname}'.",
		) from exc

	if not infos:
		raise TransferError("dns_resolution_failed", f"No DNS records found for host '{hostname}'.")

	pinned_ip: str | None = None
	for _family, _socktype, _proto, _canonname, sockaddr in infos:
		ip_str = sockaddr[0]
		if not is_public_ip(ip_str):
			raise TransferError(
				"ssrf_blocked",
				f"Host '{hostname}' resolved to a non-public IP address and was blocked.",
			)
		if pinned_ip is None:
			pinned_ip = ip_str

	assert pinned_ip is not None
	return pinned_ip


class PinnedHTTPSConnection(http.client.HTTPSConnection):
	"""HTTPSConnection that connects directly to a pre-validated IP while preserving TLS SNI."""

	def __init__(
		self,
		host: str,
		pinned_ip: str,
		port: int = 443,
		timeout: float = 30.0,
		context: ssl.SSLContext | None = None,
	):
		self._pinned_ip = pinned_ip
		super().__init__(
			host=host,
			port=port,
			timeout=timeout,
			context=context or ssl.create_default_context(),
		)

	def connect(self) -> None:
		raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
		self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)

	def __enter__(self) -> PinnedHTTPSConnection:
		return self

	def __exit__(self, exc_type, exc_val, exc_tb) -> None:
		self.close()


def _staging_dir() -> Path:
	site_path = Path(frappe.get_site_path())
	target = site_path / STAGING_SUBDIR
	target.mkdir(parents=True, exist_ok=True)
	return target


def _sanitize_filename(filename: str | None, mime_type: str | None) -> str:
	name = os.path.basename((filename or "").strip()) or "upload"
	name = name.replace("\x00", "")
	if "." not in name and mime_type:
		ext = mimetypes.guess_extension(mime_type.split(";")[0].strip())
		if ext:
			name = f"{name}{ext}"
	return name[:180]


def _validate_magic_and_mime(head: bytes, mime_type: str, config: RuntimeConfig) -> str:
	clean_mime = mime_type.split(";")[0].strip().lower()
	if clean_mime not in config.allowed_mime_types:
		raise TransferError(
			"mime_not_allowed",
			f"MIME type '{clean_mime}' is not allowed.",
		)

	if clean_mime == "application/pdf" and not head.startswith(b"%PDF-"):
		raise TransferError("invalid_file_content", "File header does not match application/pdf.")
	if clean_mime == "image/png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
		raise TransferError("invalid_file_content", "File header does not match image/png.")
	if clean_mime == "image/jpeg" and not head.startswith(b"\xff\xd8\xff"):
		raise TransferError("invalid_file_content", "File header does not match image/jpeg.")
	if clean_mime == "image/webp" and not (head.startswith(b"RIFF") and head[8:12] == b"WEBP"):
		raise TransferError("invalid_file_content", "File header does not match image/webp.")
	if clean_mime in (
		"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
		"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
	) and not head.startswith(b"PK\x03\x04"):
		raise TransferError("invalid_file_content", f"File header does not match {clean_mime}.")

	return clean_mime


def _run_malware_scan(path: Path) -> None:
	scanner = shutil.which("clamdscan") or shutil.which("clamscan")
	if not scanner:
		raise TransferError(
			"malware_scanner_missing",
			"Malware scan is required, but clamdscan/clamscan is not installed.",
		)
	proc = subprocess.run(
		[scanner, "--no-summary", str(path)],
		capture_output=True,
		text=True,
		timeout=60,
		check=False,
	)
	if proc.returncode == 1:
		path.unlink(missing_ok=True)
		raise TransferError("malware_detected", "Uploaded file failed malware scan.")
	if proc.returncode not in (0,):
		path.unlink(missing_ok=True)
		raise TransferError(
			"malware_scan_error",
			f"Malware scanner exited with status {proc.returncode}.",
		)


def _validate_https_url(raw_url: str, config: RuntimeConfig) -> tuple[str, int, str]:
	parsed = urlsplit(raw_url)
	if parsed.scheme.lower() != "https":
		raise TransferError("invalid_url_scheme", "Only https:// URLs are permitted for file downloads.")
	if parsed.username or parsed.password:
		raise TransferError("invalid_url", "URLs containing userinfo credentials are not permitted.")
	hostname = (parsed.hostname or "").strip().lower()
	if not hostname:
		raise TransferError("invalid_url", "Download URL is missing a hostname.")
	if not is_host_allowed(hostname, config.allowed_upload_hosts):
		# Hostname-only diagnostic error: never leak full URL or query tokens.
		raise TransferError(
			"host_not_allowed",
			f"Host '{hostname}' is not in Allowed Upload Source Hosts.",
			details={"hostname": hostname},
		)
	port = parsed.port or 443
	path_and_query = parsed.path or "/"
	if parsed.query:
		path_and_query = f"{path_and_query}?{parsed.query}"
	return hostname, port, path_and_query


def download_source_to_staging(
	url: str,
	filename: str | None,
	declared_mime: str | None,
	config: RuntimeConfig,
) -> StagedFile:
	"""Stream an HTTPS file via DNS-pinned connection into private staging."""
	current_url = url
	deadline = time.monotonic() + config.transfer_timeout_seconds

	for _hop in range(MAX_REDIRECTS + 1):
		hostname, port, path_and_query = _validate_https_url(current_url, config)
		pinned_ip = resolve_and_pin_host(hostname, port)
		remaining = max(1.0, deadline - time.monotonic())

		with PinnedHTTPSConnection(hostname, pinned_ip, port=port, timeout=remaining) as conn:
			conn.request("GET", path_and_query, headers={"User-Agent": "frappe_files_mcp/1.0"})
			resp = conn.getresponse()

			if resp.status in (301, 302, 303, 307, 308):
				location = resp.getheader("Location")
				resp.read()
				if not location:
					raise TransferError("redirect_missing_location", "Redirect response missing Location header.")
				current_url = urljoin(current_url, location)
				continue

			if resp.status < 200 or resp.status >= 300:
				raise TransferError(
					"download_http_error",
					f"Upstream host '{hostname}' returned HTTP {resp.status}.",
				)

			content_length = resp.getheader("Content-Length")
			if content_length and content_length.isdigit() and int(content_length) > config.max_file_size_bytes:
				raise TransferError(
					"file_too_large",
					f"File exceeds maximum allowed size of {config.max_file_size_mb} MB.",
				)

			header_mime = resp.getheader("Content-Type") or ""
			guess_mime = (
				(declared_mime or "").strip()
				or header_mime.split(";")[0].strip()
				or mimetypes.guess_type(filename or "")[0]
				or "application/octet-stream"
			)

			staging_path = _staging_dir() / f"{uuid.uuid4().hex}"
			hasher = hashlib.sha256()
			total_bytes = 0
			head = b""

			try:
				with open(staging_path, "wb") as out:
					while True:
						if time.monotonic() > deadline:
							raise TransferError("transfer_timeout", "File download exceeded transfer timeout.")
						chunk = resp.read(CHUNK_SIZE)
						if not chunk:
							break
						total_bytes += len(chunk)
						if total_bytes > config.max_file_size_bytes:
							raise TransferError(
								"file_too_large",
								f"File exceeds maximum allowed size of {config.max_file_size_mb} MB.",
							)
						if len(head) < 32:
							head += chunk[: 32 - len(head)]
						hasher.update(chunk)
						out.write(chunk)
			except Exception:
				staging_path.unlink(missing_ok=True)
				raise

			if total_bytes == 0:
				staging_path.unlink(missing_ok=True)
				raise TransferError("empty_file", "Downloaded file is empty.")

			clean_mime = _validate_magic_and_mime(head, guess_mime, config)
			if config.require_malware_scan:
				_run_malware_scan(staging_path)

			safe_name = _sanitize_filename(filename, clean_mime)
			return StagedFile(
				staging_path=str(staging_path),
				filename=safe_name,
				mime_type=clean_mime,
				size_bytes=total_bytes,
				sha256=hasher.hexdigest(),
				source_kind="openai_file_param",
			)

	raise TransferError("too_many_redirects", "Exceeded maximum number of HTTPS redirects.")


def stage_base64_file(
	content_base64: str,
	filename: str | None,
	declared_mime: str | None,
	config: RuntimeConfig,
) -> StagedFile:
	try:
		raw = base64.b64decode(content_base64, validate=True)
	except (binascii.Error, ValueError) as exc:
		raise TransferError("invalid_base64", "content_base64 is not valid base64.") from exc

	if not raw:
		raise TransferError("empty_file", "Decoded base64 file is empty.")
	if len(raw) > config.max_file_size_bytes:
		raise TransferError(
			"file_too_large",
			f"File exceeds maximum allowed size of {config.max_file_size_mb} MB.",
		)

	guess_mime = (
		(declared_mime or "").strip()
		or mimetypes.guess_type(filename or "")[0]
		or "application/octet-stream"
	)
	clean_mime = _validate_magic_and_mime(raw[:32], guess_mime, config)
	staging_path = _staging_dir() / f"{uuid.uuid4().hex}"
	staging_path.write_bytes(raw)
	if config.require_malware_scan:
		_run_malware_scan(staging_path)

	return StagedFile(
		staging_path=str(staging_path),
		filename=_sanitize_filename(filename, clean_mime),
		mime_type=clean_mime,
		size_bytes=len(raw),
		sha256=hashlib.sha256(raw).hexdigest(),
		source_kind="base64",
	)


def stage_erp_file_id(source_file_id: str, config: RuntimeConfig) -> StagedFile:
	"""Validate an existing Frappe File document for attachment."""
	if (source_file_id.startswith("file_") or source_file_id.startswith("file-")) and not frappe.db.exists(
		"File", source_file_id
	):
		raise TransferError(
			"openai_file_id_misuse",
			(
				f"'{source_file_id}' looks like a ChatGPT/OpenAI file ID rather than a Frappe File name. "
				"Pass ChatGPT uploads in the 'files' parameter (openai/fileParams) so ChatGPT provides a download_url."
			),
		)

	if not frappe.db.exists("File", source_file_id):
		raise TransferError("file_not_found", f"Frappe File '{source_file_id}' was not found.")

	file_doc = frappe.get_doc("File", source_file_id)
	from frappe_files_mcp.mcp.permissions import ensure_file_read

	ensure_file_read(file_doc)
	content = file_doc.get_content()
	raw = content if isinstance(content, bytes) else str(content).encode("utf-8")
	guess_mime = mimetypes.guess_type(file_doc.file_name or "")[0] or "application/octet-stream"
	clean_mime = _validate_magic_and_mime(raw[:32], guess_mime, config)

	return StagedFile(
		staging_path="",
		filename=file_doc.file_name or source_file_id,
		mime_type=clean_mime,
		size_bytes=len(raw),
		sha256=hashlib.sha256(raw).hexdigest(),
		source_kind="erp_file_id",
		existing_file_name=file_doc.name,
	)


def stage_file_inputs(items: list[FileSourceInput | dict], config: RuntimeConfig) -> list[StagedFile]:
	"""Validate and stage all incoming file inputs before any document mutation."""
	if not items:
		raise TransferError("no_files", "At least one file must be provided.")
	if len(items) > config.max_files_per_call:
		raise TransferError(
			"too_many_files",
			f"At most {config.max_files_per_call} files may be uploaded per call.",
		)

	staged: list[StagedFile] = []
	try:
		for raw_item in items:
			item = raw_item if isinstance(raw_item, FileSourceInput) else FileSourceInput.model_validate(raw_item)
			url = item.download_url or item.url
			if url:
				staged.append(download_source_to_staging(url, item.filename, item.mime_type, config))
			elif item.content_base64:
				staged.append(stage_base64_file(item.content_base64, item.filename, item.mime_type, config))
			elif item.source_file_id:
				staged.append(stage_erp_file_id(item.source_file_id, config))
			else:
				raise TransferError(
					"invalid_file_source",
					"Each file entry must provide download_url (or url), content_base64, or source_file_id.",
				)
	except Exception:
		cleanup_staged_files(staged)
		raise
	return staged


def cleanup_staged_files(staged: list[StagedFile]) -> None:
	for item in staged:
		if item.staging_path:
			Path(item.staging_path).unlink(missing_ok=True)


def cleanup_stale_staging_files(max_age_hours: int = 24) -> int:
	"""Daily scheduler job to remove orphaned staging files older than max_age_hours."""
	staging = _staging_dir()
	cutoff = time.time() - (max_age_hours * 3600)
	removed = 0
	for entry in staging.iterdir():
		if entry.is_file() and entry.stat().st_mtime < cutoff:
			entry.unlink(missing_ok=True)
			removed += 1
	return removed
