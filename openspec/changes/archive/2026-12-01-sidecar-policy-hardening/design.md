Record the destination host (`%>rd`) and denial cause without the request URI.
Squid 6 derives `%rp` from the request path, which can include a query string.
Omit the path to keep query text out of raw access records. Request headers
remain absent. Keep historical records parseable and redact their URI field
when displaying the access log.

Reuse the existing `state["reload_fingerprint"]` (updated only after `sbx-reload` and readiness succeed) as the applied policy revision. Expose `applied_revision` and on-disk `configured_revision` in `status` (human and `--json`) alongside the existing `drift` (`reload`, `restart`, `error`) fields, and include the applied revision in `reload`/`allow`/`service` apply messages. No new lock or state file is needed.
