# Researcher Sandbox

A deliberately unassigned local-LLM sandbox. `app.py` runs a non-root Debian agent container, talks to a local `llama-server` OpenAI-compatible endpoint, and optionally serves a small browser UI.

## Requirements

- Docker Engine and Docker Compose
- A local `llama-server` listening on `http://127.0.0.1:8080/v1` (override with `LLAMA_BASE_URL` when launching the harness)

## Run

```bash
python3 app.py --autostart --webui
```

Then open <http://127.0.0.1:6205>. The conversation addresses the model as **Researcher**. The UI uses a WebSocket for live token delivery and includes Reasoning, Conversation, Recent tool calls, and a `/home/agent` file browser. With `--autostart`, sessions continue forever; each session has a bounded context and hands off through the journal.

Useful options:

```text
--reset       Remove and recreate the persistent /home/agent volume
--autostart   Start the compose services before opening the harness
--webui       Serve the browser UI
--steps N     Maximum tool actions per session (default: 24)
--llama URL   OpenAI-compatible llama-server URL
```

The agent can use shell, keyless Purili web search, Wikipedia, package installation, and confined file tools. Purili also exposes a no-auth MCP endpoint at `https://puri.li/mcp`; the harness uses its documented JSON search endpoint directly because the harness itself is not an MCP client. File tools can only access `/home/agent`; `delete_file` moves files into `/home/agent/.trash` so accidental deletion is recoverable during the current volume's lifetime. Every call and result is recorded in `/home/agent/tool-log.jsonl` and the agent is instructed to write `/home/agent/journal.md` before a session ends.

## Security model

The agent container has no host mounts, Docker socket, privileges, sudo, secrets, or host environment variables. It runs as UID 1000 with dropped capabilities, `no-new-privileges`, tmpfs-backed temporary apt state, resource limits, and a dedicated Docker `internal` network. The only peer on that network is the allowlisted Debian-mirror apt proxy. The proxy has its own egress network and rejects non-Debian hosts.

This is a containment boundary, not a kernel sandbox. Keep Docker and the host patched, and do not treat a local LLM as trusted code.

## Checks

```bash
python3 app.py --test
```

The test command verifies container network isolation, package installation, and journal persistence across a restart, and prints the results.
