// Copyright (c) 2026, ztechnium and Contributors
// License: MIT. See LICENSE

frappe.ui.form.on("Frappe Files MCP Settings", {
	refresh(frm) {
		if (!frm.doc.mcp_endpoint_url) {
			return;
		}
		frm.add_custom_button(__("Copy MCP URL"), () => {
			frappe.utils.copy_to_clipboard(frm.doc.mcp_endpoint_url);
			frappe.show_alert({
				message: __("MCP Endpoint URL copied to clipboard"),
				indicator: "green",
			});
		});
	},
});
