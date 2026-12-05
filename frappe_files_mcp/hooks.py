app_name = "frappe_files_mcp"
app_title = "Frappe Files MCP"
app_publisher = "ztechnium"
app_description = (
	"Portable Frappe v16+ MCP gateway for bidirectional ChatGPT file exchange, "
	"private attachment reading, and on-demand report/document exports."
)
app_email = "dev@ztechnium.com"
app_license = "MIT"

after_migrate = [
	"frappe_files_mcp.mcp.discovery.refresh_discovery_cache",
]

scheduler_events = {
	"daily": [
		"frappe_files_mcp.mcp.incoming.cleanup_stale_staging_files",
	],
}
