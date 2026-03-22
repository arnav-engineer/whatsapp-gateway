"""
main.py
~~~~~~~

Terminal-based WhatsApp client built with `textual`.

Connects to the WhatsApp Bridge via :class:`WhatsAppGateway`, displays
incoming messages in a chat-style TUI, and lets the user send replies.

Usage
-----
    uv run python main.py
    uv run whatsapp-tui
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical
from textual.reactive import reactive
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    ListItem,
    ListView,
    Static,
)

from whatsapp_gateway import WhatsAppGateway

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

INBOUND_LOG_PATH: Path = Path(".state/inbound_messages.jsonl")
"""Path where every received message is appended as a single JSON line."""

MAX_LOG_RETRIES: int = 3
"""Number of times to retry a failed log-append before giving up."""


# ---------------------------------------------------------------------------
# Reusable widgets
# ---------------------------------------------------------------------------


class Message(Static):
    """Renders a single chat bubble in the scrollable chat area."""

    def __init__(
        self,
        sender: str,
        content: str,
        timestamp: float,
        is_me: bool = False,
    ) -> None:
        super().__init__()
        self.sender = sender
        self.content = content
        self.timestamp = timestamp
        self.is_me = is_me

    def render(self) -> str:
        """Format the message with sender, time, and content."""
        time_str = datetime.fromtimestamp(self.timestamp).strftime("%H:%M")
        if self.is_me:
            return (
                f"[bold blue]Me[/bold blue] [dim]({time_str})[/dim]:\n"
                f"{self.content}\n"
            )
        # Show only the local part of the JID for readability.
        sender_name = self.sender.split("@")[0]
        return (
            f"[bold magenta]{sender_name}[/bold magenta] "
            f"[dim]({time_str})[/dim]:\n{self.content}\n"
        )


class ChatListItem(ListItem):
    """A single entry in the sidebar chat list, storing the JID."""

    def __init__(self, jid: str, label: str) -> None:
        super().__init__(Label(f"📱 {label}"))
        self.jid = jid


class NewChatModal(ModalScreen[Optional[str]]):
    """Modal dialog to start a new conversation by phone number."""

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-container"):
            yield Label("Enter Phone Number (e.g. 1234567890):")
            yield Input(placeholder="Number…", id="new-chat-input")
            with Horizontal():
                yield Button("Cancel", variant="error", id="cancel-btn")
                yield Button("Start", variant="success", id="start-btn")

    @on(Button.Pressed, "#cancel-btn")
    def cancel(self) -> None:
        """Dismiss modal without starting a chat."""
        self.dismiss(None)

    @on(Button.Pressed, "#start-btn")
    @on(Input.Submitted, "#new-chat-input")
    def start_chat(self) -> None:
        """Validate input and dismiss modal with the resulting JID."""
        raw: str = self.query_one("#new-chat-input", Input).value.strip()
        if not raw:
            self.dismiss(None)
            return

        # Auto-append the WhatsApp suffix when the user just types a number.
        if not raw.endswith("@s.whatsapp.net") and not raw.endswith("@g.us"):
            raw = f"{raw}@s.whatsapp.net"

        self.dismiss(raw)


# ---------------------------------------------------------------------------
# Main TUI Application
# ---------------------------------------------------------------------------


class WhatsAppTUI(App):
    """Textual application — the TUI entry-point for WhatsApp Gateway."""

    CSS = """\
    Screen {
        background: $surface;
    }

    #sidebar {
        width: 35;
        background: $panel;
        border-right: tall $primary;
    }

    #sidebar-header {
        padding: 1;
        background: $primary;
        color: white;
        text-align: center;
        text-style: bold;
    }

    #chat-list {
        height: 1fr;
    }

    #new-chat-btn {
        width: 1fr;
        margin: 1;
    }

    #main-content {
        width: 1fr;
    }

    #chat-title {
        height: 3;
        background: $panel;
        padding: 1;
        border-bottom: solid $primary;
        text-align: center;
    }

    #chat-area {
        height: 1fr;
        padding: 1;
    }

    #input-container {
        height: 3;
        border-top: solid $primary;
        padding: 0 1;
    }

    Input {
        border: none;
        width: 1fr;
    }

    #modal-container {
        width: 40;
        height: auto;
        background: $surface;
        border: thick $primary;
        padding: 1;
        align: center middle;
    }

    #modal-container Horizontal {
        height: auto;
        margin-top: 1;
        align: center middle;
    }

    #modal-container Button {
        margin: 0 1;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit", show=True),
        Binding("n", "new_chat", "New Chat", show=True),
    ]

    # Reactive properties drive automatic UI updates.
    current_chat: reactive[Optional[str]] = reactive(None)
    bridge_status: reactive[str] = reactive("Connecting…")

    def __init__(self) -> None:
        super().__init__()
        self.gateway = WhatsAppGateway(
            on_message=self.on_whatsapp_message,
            on_status=self.on_whatsapp_status,
        )
        # In-memory message store, keyed by JID.
        self.messages: Dict[str, List[Dict[str, Any]]] = {}
        # Ordered list of JIDs in the sidebar.
        self.chats: List[str] = []
        # Friendly display names, keyed by JID.
        self.chat_labels: Dict[str, str] = {}

    # ------------------------------------------------------------------
    # Compose & mount
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal():
            with Vertical(id="sidebar"):
                yield Label("WHATSAPP GATEWAY", id="sidebar-header")
                yield Button("➕ New Chat", id="new-chat-btn", variant="primary")
                yield ListView(id="chat-list")
            with Vertical(id="main-content"):
                yield Static(
                    "Select a chat or press [bold]n[/bold] to start a conversation",
                    id="chat-title",
                )
                yield ScrollableContainer(id="chat-area")
                with Horizontal(id="input-container"):
                    yield Input(placeholder="Type a message…", id="message-input")
        yield Footer()

    async def on_mount(self) -> None:
        """Called once the TUI is ready."""
        self.title = "WhatsApp Terminal"
        self.sub_title = "Initializing…"
        # Fire-and-forget the gateway connection loop.
        asyncio.create_task(self.gateway.start())
        self.query_one("#message-input", Input).focus()

    async def on_unmount(self) -> None:
        """Ensure a clean shutdown of the gateway."""
        await self.gateway.stop()

    # ------------------------------------------------------------------
    # Reactive watchers
    # ------------------------------------------------------------------

    def watch_bridge_status(self, status: str) -> None:
        """Update the subtitle whenever bridge_status changes."""
        self.sub_title = f"Status: {status}"

    # ------------------------------------------------------------------
    # WhatsApp callbacks (invoked by the gateway)
    # ------------------------------------------------------------------

    async def on_whatsapp_status(self, event_type: str, data: Any) -> None:
        """Handle bridge-level status events."""
        if event_type == "status":
            self.bridge_status = str(data).capitalize()
        elif event_type == "qr":
            self.notify(
                "QR Code received! Scan it in the bridge terminal.",
                severity="warning",
                timeout=10,
            )
        elif event_type == "error":
            self.notify(f"Bridge Error: {data}", severity="error")

    async def on_whatsapp_message(self, msg: Dict[str, Any]) -> None:
        """Handle an incoming WhatsApp message from the gateway."""
        jid: str = msg.get("sender", "")
        if not jid:
            return  # Safety: ignore messages without a sender.

        label: str = msg.get("pushName") or jid.split("@")[0]

        # Ensure per-chat storage exists.
        if jid not in self.messages:
            self.messages[jid] = []
        await self.ensure_chat(jid, label)

        msg["direction"] = "in"
        self.messages[jid].append(msg)

        # Persist to disk asynchronously.
        await self._log_inbound_message(msg)

        # Update UI or notify.
        if self.current_chat == jid:
            await self._add_message_to_ui(msg)
        else:
            self.notify(
                f"New message from {self.chat_label(jid)}",
                severity="information",
            )

    # ------------------------------------------------------------------
    # Chat management helpers
    # ------------------------------------------------------------------

    def chat_label(self, jid: str, fallback: Optional[str] = None) -> str:
        """Return/set the display label for a JID."""
        if fallback:
            self.chat_labels[jid] = fallback
        return self.chat_labels.get(jid, jid.split("@")[0])

    async def ensure_chat(self, jid: str, label: Optional[str] = None) -> None:
        """Add *jid* to the sidebar if it isn't already present."""
        if jid in self.chats:
            # Just refresh the label.
            self.chat_label(jid, label)
            return

        self.chats.append(jid)
        await self.query_one("#chat-list", ListView).append(
            ChatListItem(jid, self.chat_label(jid, label))
        )

    async def open_chat(self, jid: str) -> None:
        """Switch the main content area to show *jid*'s conversation."""
        self.current_chat = jid
        self.query_one("#chat-title", Static).update(
            f"[bold]Chatting with {self.chat_label(jid)}[/bold]"
        )

        # Sync the sidebar selection.
        chat_list = self.query_one("#chat-list", ListView)
        if jid in self.chats:
            chat_list.index = self.chats.index(jid)

        # Re-render messages for the selected chat.
        chat_area = self.query_one("#chat-area", ScrollableContainer)
        await chat_area.remove_children()
        for msg in self.messages.get(jid, []):
            await self._add_message_to_ui(msg)

        self.query_one("#message-input", Input).focus()

    # ------------------------------------------------------------------
    # Message rendering
    # ------------------------------------------------------------------

    async def _add_message_to_ui(self, msg: Dict[str, Any]) -> None:
        """Mount a :class:`Message` widget for *msg* in the chat area."""
        chat_area = self.query_one("#chat-area", ScrollableContainer)
        is_me: bool = msg.get("direction") == "out"
        sender: str = (
            "Me"
            if is_me
            else self.chat_label(
                msg.get("sender", "unknown"), msg.get("pushName")
            )
        )
        await chat_area.mount(
            Message(
                sender=sender,
                content=msg.get("content", ""),
                timestamp=msg.get("timestamp", datetime.now().timestamp()),
                is_me=is_me,
            )
        )
        chat_area.scroll_end(animate=False)

    # ------------------------------------------------------------------
    # Inbound message logging (disk persistence)
    # ------------------------------------------------------------------

    async def _log_inbound_message(self, msg: Dict[str, Any]) -> None:
        """Persist *msg* to the JSONL log file (runs in a thread)."""
        payload: Dict[str, Any] = {
            "sender": msg.get("sender", ""),
            "push_name": msg.get("pushName", ""),
            "content": msg.get("content", ""),
            "timestamp": msg.get("timestamp", datetime.now(tz=timezone.utc).timestamp()),
            "logged_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        try:
            await asyncio.to_thread(self._append_log_line, payload)
        except OSError as exc:
            # Log-file write failures should never crash the app.
            self.log.error(f"Failed to persist inbound message: {exc}")

    @staticmethod
    def _append_log_line(payload: Dict[str, Any]) -> None:
        """Blocking helper — appends a single JSON line to the log file."""
        INBOUND_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with INBOUND_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    @on(Button.Pressed, "#new-chat-btn")
    def action_new_chat(self) -> None:
        """Open the new-chat modal dialog."""
        self.push_screen(NewChatModal(), self._on_new_chat_dismissed)

    async def _on_new_chat_dismissed(self, jid: Optional[str]) -> None:
        """Create and open the chat selected in the modal."""
        if not jid:
            return
        await self.ensure_chat(jid)
        await self.open_chat(jid)

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Switch to the chat selected in the sidebar."""
        if isinstance(event.item, ChatListItem):
            await self.open_chat(event.item.jid)

    @on(Input.Submitted, "#message-input")
    async def on_input_submitted(self, event: Input.Submitted) -> None:
        """Send the typed message when the user presses Enter."""
        text: str = event.value.strip()
        if not text:
            return

        if not self.current_chat:
            self.notify(
                "Please select or create a chat first!", severity="warning"
            )
            return

        # Attempt to send; surface errors in the TUI.
        try:
            await self.gateway.send_message(self.current_chat, text)
        except RuntimeError as exc:
            self.notify(str(exc), severity="error")
            return

        # Record the outbound message locally.
        msg: Dict[str, Any] = {
            "sender": self.current_chat,
            "content": text,
            "timestamp": datetime.now().timestamp(),
            "direction": "out",
        }
        self.messages.setdefault(self.current_chat, []).append(msg)

        await self._add_message_to_ui(msg)
        event.input.value = ""


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    """Run the Textual TUI application."""
    app = WhatsAppTUI()
    app.run()


if __name__ == "__main__":
    main()
