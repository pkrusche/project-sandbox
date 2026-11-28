## ADDED Requirements

### Requirement: Access logs exclude credentials and query strings

The sidecar SHALL omit URL user information, query strings and request header values from access logs, including plain HTTP and intercepted requests. Denial records SHALL still identify the destination host and cause.

#### Scenario: A denied request contains a query token

- **WHEN** the sidecar logs a denied request with a synthetic token in the query or authorization header
- **THEN** the raw runtime log and CLI denial output identify the host and cause without including the token
