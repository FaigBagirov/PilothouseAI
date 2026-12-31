# PilothouseAI architecture

Two diagrams: the parts and how they talk, and the path of one message with a tool approval.
Claude and Claude Code are trademarks of Anthropic, PBC. PilothouseAI is an independent project and is not endorsed by Anthropic.
Details of each part: [README](../README.md) (Architecture, Security notes).

## Parts

```mermaid
flowchart LR
  P["Browser on a phone or PC"] -->|"HTTPS through a VPN or reverse proxy,<br/>or http://127.0.0.1 on the same PC"| W["Web server<br/>web/server.py (FastAPI)<br/>login, 2FA, chat, file viewer"]
  W -->|"OpenAI-compatible API"| L["LiteLLM gateway"] --> M["LLM providers<br/>(Groq, Gemini, OpenRouter, ...)"]
  W -->|"HTTP + X-Bridge-Token<br/>keep-alive"| B["Bridge<br/>bridge/bridge_service.py<br/>127.0.0.1 only, Windows"]
  B -->|"reads"| J["Claude Code chat files<br/>(.jsonl) + read cache (SQLite)"]
  B -->|"starts, attaches"| H1["Console host #1<br/>console_host.py"]
  B -->|"starts, attaches"| H2["Console host #N"]
  H1 -->|"stdin / stdout stream-json"| C1["claude CLI"]
  H2 --> C2["claude CLI"]
  C1 -.->|"MCP tools: interface<br/>(list, read, message, create_session)"| B
  W -->|"Web Push"| P
  W -.->|"optional"| T["Text-to-speech server<br/>(Silero, local)"]
```

* The bridge has two clients: the **web server** and the `interface` MCP server that each Claude session starts. Both read the bridge's
  token file, and every bridge request except `/health` carries that token. Because a session runs as the same Windows user, it can read
  the token too (see README, Security notes, "Same Windows user").
* A **console host** owns one `claude` process. It runs outside the bridge's job object, so a bridge restart does not end the session;
  the new bridge re-attaches and replays the host's event log.
* The **gateway** serves the free-model chat and voice input (transcription) on both pages; Claude sessions themselves do not use it.

## One message with a tool approval

```mermaid
sequenceDiagram
  participant U as You (browser)
  participant W as Web server
  participant B as Bridge
  participant H as Console host
  participant C as claude CLI
  U->>W: send message (login token)
  W->>B: POST /send (bridge token)
  B->>H: write the message line
  H->>C: stdin (stream-json)
  C-->>H: stream events (text, tool call)
  C-->>H: control_request can_use_tool (waits)
  H-->>B: event log lines
  W->>B: poll the thread
  B-->>W: thread + pending approval
  W-->>U: approval card (+ Web Push, sound)
  U->>W: Allow or Deny
  W->>B: POST /console/approve
  B->>H: control_response
  H->>C: stdin
  C-->>H: tool result, answer
  W->>B: poll (only new messages)
  B-->>W: answer
  W-->>U: answer shown
```

* An approval has **no time limit**: the CLI waits until you press a button. Stop or "return to the app" denies the waiting approvals.
* With permission mode `manual` every tool call goes through this card; `auto` (the default) lets the CLI decide.
* A request that broke after it was sent to the bridge is not sent again; the page says it may have been delivered.
