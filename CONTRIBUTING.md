# Contributing to Frappe Files MCP

Thank you for contributing to `frappe_files_mcp`!

## Git Flow Workflow

- `main`: Production-ready releases tagged with `vX.Y.Z`.
- `develop`: Integration branch for upcoming releases.
- `feature/*`: Feature branches created from `develop` and merged back via `--no-ff`.
- `release/*`: Release preparation branches cut from `develop`, merged into `main` and back into `develop`.

## Local Development & Testing

Run the unit test suite using your Frappe v16 bench Python environment:

```bash
/path/to/frappe-bench/env/bin/python -m unittest discover -s frappe_files_mcp/tests -v
```

Before opening a pull request:
1. Ensure all unit tests pass.
2. Keep the codebase 100% generic (no site-specific domains, credentials, or private DocTypes).
3. Update `CHANGELOG.md` and `docs/` if you add or modify tool schemas or settings.
