# Copyright (c) 2026, ztechnium and Contributors
# License: MIT. See LICENSE

from __future__ import annotations

import logging

import frappe

from frappe_files_mcp.mcp.config import LOGGER_NAME

logger = logging.getLogger(LOGGER_NAME)


def refresh_discovery_cache() -> None:
	"""Synchronously rebuild Frappe's API discovery cache after migrate."""
	try:
		from frappe.api.discovery import build_cache

		build_cache()
		logger.info("Refreshed Frappe API discovery cache after migrate.")
	except Exception as exc:
		logger.warning("Could not refresh Frappe API discovery cache: %s", exc)
