"""
whatsapp_gateway.py
~~~~~~~~~~~~~~~~~~~

Async WebSocket client that connects to the WhatsApp Bridge Server
(TypeScript / Bun) and exposes a clean callback-driven API for
sending and receiving WhatsApp messages.

Usage
-----
    gw = WhatsAppGateway(
        on_message=my_message_handler,
        on_status=my_status_handler,
    )
    await gw.start()   # blocks until gw.stop() is called
    await gw.send_message("1234567890@s.whatsapp.net", "Hello!")
"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional

import websockets
from loguru import logger

__all__ = ["WhatsAppGateway"]

# ---------------------------------------------------------------------------
# Defaults & tunables
# ---------------------------------------------------------------------------

DEFAULT_BRIDGE_URL: str = "ws://localhost:3001"
"""Default WebSocket URL of the bridge server (localhost-only)."""

RECONNECT_BASE_DELAY_S: float = 5.0
"""Base delay between reconnection attempts (seconds)."""

RECONNECT_MAX_DELAY_S: float = 60.0
"""Maximum back-off delay between reconnection attempts (seconds)."""

DEDUP_CACHE_SIZE: int = 2_000
"""Number of recently-seen message IDs to keep for deduplication."""


# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------

class WhatsAppGateway:
    """Maintains a persistent WebSocket link to the TS bridge and dispatches
    incoming events to user-supplied callbacks.

    Parameters
    ----------
    bridge_url : str
        WebSocket URL of the bridge server.
    bridge_token : str | None
        Optional auth token the bridge expects on the first message.
    on_message : callable | None
        ``async def handler(msg: dict) -> None`` — called for each inbound
        WhatsApp message.
    on_status : callable | None
        ``async def handler(event: str, data: Any) -> None`` — called for
        QR, status, sent-ack, and error events.
    """

    def __init__(
        self,
        bridge_url: str = DEFAULT_BRIDGE_URL,
        bridge_token: Optional[str] = None,
        on_message: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_status: Optional[Callable[[str, Any], None]] = None,
    ) -> None:
        self.bridge_url: str = bridge_url
        self.bridge_token: Optional[str] = bridge_token
        self.on_message_callback = on_message
        self.on_status_callback = on_status

        # Deduplication: bounded LRU of recently-seen message IDs.
        self._processed_ids: OrderedDict[str, bool] = OrderedDict()

        # Internal state
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._running: bool = False
        self._reconnect_delay: float = RECONNECT_BASE_DELAY_S

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Connect to the bridge and listen for messages.

        Automatically reconnects with exponential back-off on failure.
        Blocks until :meth:`stop` is called.
        """
        self._running = True
        while self._running:
            try:
                logger.info("Connecting to WhatsApp bridge at {}…", self.bridge_url)
                async with websockets.connect(self.bridge_url) as ws:
                    self._ws = ws
                    self._reconnect_delay = RECONNECT_BASE_DELAY_S  # reset on success

                    # Authenticate if a token was configured.
                    if self.bridge_token:
                        await ws.send(
                            json.dumps({"type": "auth", "token": self.bridge_token})
                        )

                    logger.success("Connected to WhatsApp bridge")

                    async for raw_message in ws:
                        await self._handle_bridge_message(raw_message)

            except websockets.ConnectionClosedError as exc:
                logger.warning("Bridge connection closed: {}", exc)
            except OSError as exc:
                # Covers DNS / TCP-level failures (ConnectionRefusedError, etc.)
                logger.error("Bridge connection error (OS): {}", exc)
            except Exception as exc:  # noqa: BLE001 – catch-all for resilience
                logger.error("Unexpected bridge error: {}", exc)
            finally:
                self._ws = None

            if self._running:
                logger.info(
                    "Reconnecting in {:.0f}s…", self._reconnect_delay
                )
                await asyncio.sleep(self._reconnect_delay)
                # Exponential back-off capped at RECONNECT_MAX_DELAY_S
                self._reconnect_delay = min(
                    self._reconnect_delay * 2, RECONNECT_MAX_DELAY_S
                )

    async def stop(self) -> None:
        """Gracefully disconnect from the bridge."""
        self._running = False
        if self._ws is not None:
            await self._ws.close()
            self._ws = None

    # ------------------------------------------------------------------
    # Sending
    # ------------------------------------------------------------------

    async def send_message(self, to: str, text: str) -> None:
        """Send a text message via the bridge.

        Raises
        ------
        RuntimeError
            If the gateway is not connected.
        """
        if self._ws is None:
            raise RuntimeError("Cannot send message: not connected to bridge")

        payload = {"type": "send", "to": to, "text": text}
        await self._ws.send(json.dumps(payload))
        logger.debug("Sent message to {}", to)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _handle_bridge_message(self, raw: str) -> None:
        """Parse a raw JSON frame from the bridge and dispatch it."""
        try:
            msg: Dict[str, Any] = json.loads(raw)
        except json.JSONDecodeError:
            logger.error("Received non-JSON bridge frame (ignored)")
            return

        msg_type: Optional[str] = msg.get("type")

        if msg_type == "message":
            self._deduplicate_and_dispatch(msg)
        elif msg_type == "qr":
            logger.warning("QR Code received — scan it in the bridge terminal")
            await self._emit_status("qr", msg.get("qr"))
        elif msg_type == "status":
            status = msg.get("status", "unknown")
            logger.info("Bridge status update: {}", status)
            await self._emit_status("status", status)
        elif msg_type == "sent":
            logger.info("Bridge send-ack for: {}", msg.get("to", "?"))
            await self._emit_status("sent", msg)
        elif msg_type == "error":
            error = msg.get("error", "unknown error")
            logger.error("Bridge reported error: {}", error)
            await self._emit_status("error", error)
        else:
            logger.debug("Unknown bridge message type '{}' (ignored)", msg_type)

    def _deduplicate_and_dispatch(self, msg: Dict[str, Any]) -> None:
        """Check for duplicate message IDs and dispatch if new."""
        msg_id: Optional[str] = msg.get("id")

        # Skip already-processed messages (dedup).
        if msg_id and msg_id in self._processed_ids:
            return

        # Track the ID in a bounded OrderedDict (acts as LRU cache).
        if msg_id:
            self._processed_ids[msg_id] = True
            if len(self._processed_ids) > DEDUP_CACHE_SIZE:
                self._processed_ids.popitem(last=False)

        # Fire user callback.
        self._invoke_callback(self.on_message_callback, msg)

    async def _emit_status(self, event: str, data: Any) -> None:
        """Fire the status callback (if registered) with *event* and *data*."""
        self._invoke_callback(self.on_status_callback, event, data)

    # ------------------------------------------------------------------
    # Callback invocation helper
    # ------------------------------------------------------------------

    @staticmethod
    def _invoke_callback(
        callback: Optional[Callable[..., Any]], *args: Any
    ) -> None:
        """Call *callback* with *args*, transparently handling both sync and
        async callables.  Errors inside the callback are logged, never
        propagated — we must not crash the event loop over a user handler.
        """
        if callback is None:
            return
        try:
            if asyncio.iscoroutinefunction(callback):
                # Schedule the coroutine on the running loop.
                asyncio.ensure_future(callback(*args))
            else:
                callback(*args)
        except Exception as exc:  # noqa: BLE001
            logger.error("Error in user callback: {}", exc)
