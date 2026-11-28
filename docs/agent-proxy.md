# Agent proxy

`project-sandbox` can route Pi, OpenCode, and interactive or headless Bash
through an authenticated local or remote HTTP/HTTPS gateway. One local option is [`pkrusche/agentgateway-locally`](https://github.com/pkrusche/agentgateway-locally).
Install, configure, secure, start, rotate, and stop that gateway by following
its [setup](https://github.com/pkrusche/agentgateway-locally#readme),
[backend](https://github.com/pkrusche/agentgateway-locally), and security and
request-log guidance. Normal sandbox launches need only the gateway endpoint
and key.

The OpenAI-compatible LLM endpoint is loopback port 4000 under `/v1`. Port
3000 is MCP, not an LLM endpoint. Always include the `/v1` suffix in
`--agent-proxy`; omitting it sends model discovery and provider requests to
the wrong path and they will fail. With the gateway running:

```bash
project-sandbox . python:3.14 --agent pi --agent-proxy http://127.0.0.1:4000/v1 \
  --model gpt-6-luna --prompt-text 'Reply with OK'
project-sandbox . python:3.14 --agent opencode --agent-proxy http://127.0.0.1:4000/v1 \
  --model agent-proxy/gpt-6-luna --prompt-text 'Reply with OK'
project-sandbox . python:3.14 --agent bash --agent-proxy http://127.0.0.1:4000/v1 \
  --model gpt-6-luna
project-sandbox . python:3.14 --agent bash --agent-proxy http://127.0.0.1:4000/v1 \
  --model gpt-6-luna --prompt-text 'python scripts/use_openai_client.py'
```

Bash receives `OPENAI_BASE_URL`, `OPENAI_API_KEY`, and `OPENAI_MODEL`. The same
environment is available interactively and to commands executed by headless
`--prompt` / `--prompt-text` sessions. The API-key value is the narrower gateway
bearer key, not an OpenAI provider key. Bash proxy sessions also pre-configure
both Pi and OpenCode with the effective sandbox URL, gateway key, discovered models,
and selected default model, so either agent can be launched directly from the
shell without additional provider setup.

Pi and OpenCode choose the gateway API per model family, from the model ID:

| Model IDs | API | Why |
|---|---|---|
| `claude-*`, `gemini-*` | Chat completions (`/v1/chat/completions`) | agentgateway does not translate the Responses API for Anthropic, and its Responses translation for Gemini returns empty replies. |
| everything else (OpenAI) | Responses (`/v1/responses`) | Needed for reasoning models with tools. |

Pi uses `openai-completions` or `openai-responses`. OpenCode keeps the
provider's `@ai-sdk/openai-compatible` package for chat completions and maps
the other models to `@ai-sdk/openai`. Images that include OpenCode also install
an exact, OpenCode-compatible version of that package.

Known model families also get their real context window and output limit (Pi
`contextWindow`/`maxTokens`, OpenCode `limit`). These come from Pi's built-in
catalog, for example 272,000/128,000 tokens for GPT-6, 1,000,000/128,000 for
Claude 5, and 1,048,576/32,768–65,536 for Gemini 4. Where a family's models
differ, the smaller value is used. Unknown model IDs get no limits, so each
agent uses its own defaults (Pi: 128,000/16,384).

Proxy mode is gateway-only by default. The firewall omits the normal OpenAI and
Anthropic endpoint allowlist and the devcontainer's broad host-gateway rule;
only the gateway’s admitted addresses and selected TCP port are reachable. Add
other destinations deliberately with `--extra-domain DOMAIN` or
`--allow-github`. No provider endpoint is added automatically, including when a
headless Bash command invokes another CLI.

The gateway key is resolved from the first non-empty source: `pass show
agentgateway-api-key`, the variable selected by `--agent-proxy-key-env`
(default `AGENTGATEWAY_API_KEY`), then `--agent-proxy-key`. The raw option is a
last resort: although project-sandbox redacts its output, the invoking shell,
history, and process listings can already expose argv. Prefer `pass` or the
environment. Rotate the key using the gateway's procedure. HTTP 401/403 means
the listener rejected it; update the pass entry/export, then retry.

The CLI authenticates to `/models` and validates the selected model. For Bash
proxy sessions it configures both Pi and OpenCode; for other sessions it
configures the selected agent. `--dry-run` performs no pass/environment lookup,
network access, file write, or container start.

Provider configs and Apple runtime environment files are staged in
[private session inputs](security.md#private-session-inputs) outside the checkout
after image selection. Concurrent sessions cannot replace one another's keys;
teardown removes only the exiting session's files.

## Per-session tracking

Pi and OpenCode send `x-project-sandbox-session-id` with chat completions and
Responses requests to the configured gateway. The ID matches `Session:` in the
CLI output and the filename of the local record under
`$XDG_STATE_HOME/project-sandbox/sessions/` (with `~/.local/state` as the
default state directory). The record sets `agent_proxy_session_header` to
`true`. The ID consists of a timestamp and a random suffix.

Agentgateway uses the header in preference to its automatic session detection
and records it as `agentgateway.session` on request-log rows. With
`agw up --jaeger`, the same attribute is available on request spans. From the
`agentgateway-locally` checkout, use the command printed when the sandbox exits
to see request counts, token usage, and cost for that ID. [Gateway request-log
reference](https://github.com/pkrusche/agentgateway-locally/blob/main/docs/request-logs.md#per-session-usage)

```bash
uv run agw sessions SESSION_ID
```

In Bash sessions, `AGENTGATEWAY_SESSION_ID` contains the same ID. The Pi and
OpenCode configs generated for Bash send it automatically. The OpenAI Python
SDK requires the header explicitly. Set `default_headers` when
`OPENAI_BASE_URL` points to the gateway.

```python
import os

from openai import OpenAI

client = OpenAI(
    default_headers={
        "x-project-sandbox-session-id": os.environ["AGENTGATEWAY_SESSION_ID"],
    }
)
```

The header is for usage attribution. The gateway still authenticates with its
bearer key. Ollama and directly configured providers receive no sandbox
session header. Claude Code and Codex lack `--agent-proxy` support, so their
sessions are outside this tracking.

## Verification

Run the non-billable isolation check with a real container runtime:

```bash
uv run python scripts/e2e-agent-proxy-isolation.py --runtime docker
```

It checks that the gateway remains reachable while OpenAI, Anthropic, GitHub,
and an unrelated public host are unreachable. It also checks that only the
injected gateway key is present as credential-like environment state, that Pi
and OpenCode contain the expected proxy URL, model, and key, and that known host
credential files or extra mounted secret files are absent. For a real,
billable two-agent check run `scripts/check-agent-proxy.py`; it makes one
minimal LLM request with each supported agent. It reads each agent's final
assistant reply from the JSON session log and requires the marker in its text
and stop reason `stop`. Pass `--runtime` to select the container runtime; when
an agent fails, the last `--output-tail` lines (default 40) of its output are
printed with the gateway key redacted. Pass `--agentgateway-dir` to also check
that each sandbox session ID has request-log rows in `agw sessions`.

To check that each provider family actually answers through headless Pi, run
`uv run python scripts/e2e-pi-agent-proxy-models.py --runtime docker`. It makes
one billable request each to `gpt-6-luna`, `claude-haiku-5-5`, and
`gemini-4-hydrogen`; use `--model` (repeatable) to choose others. It does not
search the raw output for its marker, because Pi's JSON events echo the prompt.
Instead it reads Pi's final assistant message and requires the marker in the
reply text, `stopReason: "stop"`, and the API expected for that family. The run
log of a failing model is kept for inspection.

For local HTTP services on Apple `container`, agent-proxy and Ollama forwarding use
`host.docker.internal`. Configure that name once before using either feature:

```bash
sudo container system dns create host.docker.internal --localhost 203.0.113.113
```

This DNS/PF change can disrupt container Internet access until runtime
networking is rebuilt and might disable Private Relay. Restart the container
system after creating it:

```bash
container system stop
container system start
```

If the gateway later becomes unreachable with a curl *timeout* rather than a
refusal, the alias is registered but no longer redirecting. Re-running `dns
create` does not fix that; delete and re-create the domain, then restart the
container system. See [Apple container host alias](apple-container-dns.md).

## Remote gateways

```bash
project-sandbox --agent bash --agent-proxy https://models.corp.example/v1 --model example-model --runtime docker . python:3.12-slim
project-sandbox --agent bash --agent-proxy https://models.corp.example/api/v1 --model example-model --ca-cert /path/to/extra-ca.pem --runtime docker . python:3.12-slim
```

Remote hosts retain their scheme, hostname, effective port (443 here), and API
path. Only local HTTP endpoints use forwarding; HTTPS loopback is rejected, and
HTTPS gateways must use a DNS hostname rather than an IP address
([why](proxy-endpoints.md)).
Gateway discovery ignores ambient host proxies and rejects redirects. Both host
and sandbox TLS checks verify trust and endpoint identity before agent startup.

The Internet proxy is optional. When both are set, gateway requests bypass it,
and stopping either service leaves the other independently reachable. Remote
names are pinned by the sandbox for the session; restart after DNS changes. The
firewall grants IP/port access, which also covers other virtual hosts on that
same pair. Agent-only `--no-firewall` has ordinary DNS and no pinning guarantees.
See the [URL matrix, CA scope, and client compatibility](proxy-endpoints.md).
