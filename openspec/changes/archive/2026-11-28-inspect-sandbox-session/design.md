# Design

## Lookup and output

Look up the exact session ID in the existing per-user state directory
without scanning it. Validate the ID as a single safe registry key while
accepting historical generated IDs. Read the record using the same decoder and
liveness rules as list, including legacy schema handling. Require a JSON
object whose `session_id` matches the key. Keep the read within the registry
directory and reject symlinked or otherwise unsafe record targets.
Read-only inspection never reconciles or rewrites the record.

Proposed command status codes are 0 for a readable match, 1 for a missing
record or a read/parse error, and 2 for invalid arguments including an invalid
ID. Use distinct diagnostics for missing, unreadable and invalid records. In
JSON mode stdout is one JSON object followed by a newline on success and
empty on failure. Diagnostics go to stderr. Preserve the existing list JSON
array and its handling of unrelated records.
