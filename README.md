# WhatsApp Gateway

A terminal-based WhatsApp client built for power users. Connects through WhatsApp Web (via [Baileys](https://github.com/WhiskeySockets/Baileys)), logs every inbound message to disk, and lets you send messages to any contact or group — all from the terminal.

## Architecture

```
┌──────────────────────┐   WebSocket    ┌─────────────────────────┐
│  Python TUI          │◄──────────────►│  Bridge Server (Bun/TS) │
│  (Textual)           │  localhost:3001 │                         │
│                      │                │  ┌───────────────────┐  │
│  whatsapp_gateway.py │                │  │  WhatsApp Web     │  │
│  main.py             │                │  │  (Baileys)        │  │
└──────────────────────┘                │  └───────────────────┘  │
                                        └─────────────────────────┘
```

1. **Bridge Server** (`bridge_index.ts`, `bridge_server.ts`, `bridge_whatsapp.ts`)
   — Bun/TypeScript process that connects to WhatsApp Web using Baileys and
   exposes a local-only WebSocket API for the Python side.

2. **Terminal Client** (`main.py`, `whatsapp_gateway.py`)
   — Python/Textual TUI that renders chats, logs incoming messages to
   `.state/inbound_messages.jsonl`, and sends outbound messages via the bridge.

## Prerequisites

| Tool   | Min version | Install                              |
|--------|-------------|--------------------------------------|
| Bun    | 1.x         | `curl -fsSL https://bun.sh/install \| bash` |
| Python | 3.12+       | System package or [pyenv](https://github.com/pyenv/pyenv) |
| uv     | latest      | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |

## Quick Start

### 1. Start the bridge

```bash
bun install
bun run start
```

On first run the bridge prints a QR code. Scan it with WhatsApp → **Linked Devices** on your phone.

### 2. Start the terminal app

```bash
uv sync
uv run python main.py
```

## Environment Variables

| Variable       | Default                            | Description                              |
|----------------|------------------------------------|------------------------------------------|
| `BRIDGE_PORT`  | `3001`                             | WebSocket port for bridge ↔ TUI traffic  |
| `AUTH_DIR`     | `~/.whatsapp-gateway/auth`         | Baileys multi-device auth state folder   |
| `BRIDGE_TOKEN` | *(none)*                           | If set, the TUI must authenticate first  |
| `LOG_LEVEL`    | `warn`                             | Pino log level for the Baileys logger    |

## Features

- **Real-time messaging** — Incoming messages appear instantly in the TUI.
- **Persistent logging** — Every inbound message is appended to `.state/inbound_messages.jsonl`.
- **New chat creation** — Start a conversation by entering a phone number.
- **Auto-reconnect** — Both the bridge and the TUI reconnect with exponential back-off.
- **Deduplication** — The gateway keeps a bounded LRU cache of processed message IDs.
- **Keep-alive** — The bridge pings connected clients every 30 s to detect dead sockets.
- **Optional auth** — Set `BRIDGE_TOKEN` to require token-based authentication.

## Controls

| Key            | Action                              |
|----------------|-------------------------------------|
| `q`            | Quit                                |
| `n`            | Start a new chat                    |
| `↑` / `↓`     | Navigate chats in the sidebar       |
| `Enter`        | Send a message / submit the modal   |

## Project Structure

```
whatsapp-gateway/
├── bridge_index.ts          # TS entry-point (env config, banner, signals)
├── bridge_server.ts         # WebSocket server (auth, commands, broadcast)
├── bridge_whatsapp.ts       # Baileys wrapper (connect, message extraction)
├── qrcode-terminal.d.ts     # Type declarations for qrcode-terminal
├── whatsapp_gateway.py      # Python WebSocket client (reconnect, dedup)
├── main.py                  # Textual TUI (chat UI, logging, input)
├── package.json             # Node/Bun dependencies
├── pyproject.toml           # Python dependencies
├── tsconfig.json            # TypeScript compiler config
└── .state/                  # Runtime state (git-ignored)
    └── inbound_messages.jsonl
```

## Troubleshooting

| Symptom                        | Fix                                              |
|--------------------------------|--------------------------------------------------|
| QR code not appearing          | Ensure `bun run start` is running in a terminal  |
| "Cannot send message"          | Bridge is disconnected — check bridge logs        |
| "Auth timeout" in bridge logs  | Set matching `BRIDGE_TOKEN` on both sides         |
| Stale session                  | Delete `~/.whatsapp-gateway/auth` and re-scan QR |

## License

MIT
