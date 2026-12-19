# Squid fixture for scripts/e2e-copilot-egress.py. Same candidate Squid as the
# egress sidecar (egress-sidecar-macos design.md Decision 12).
# Pins track src/project_sandbox/sidecar_image.py (scripts/update-pins.py).
FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e
RUN apk add --no-cache squid~7.8 openssl su-exec
COPY entrypoint.sh /usr/local/bin/fixture-entrypoint
RUN chmod 0755 /usr/local/bin/fixture-entrypoint
ENTRYPOINT ["/usr/local/bin/fixture-entrypoint"]
