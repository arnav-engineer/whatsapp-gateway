/**
 * bridge_server.ts
 * ~~~~~~~~~~~~~~~~
 *
 * WebSocket server that bridges the Python TUI ↔ WhatsApp Web client.
 *
 * Security
 * --------
 * - Binds to `127.0.0.1` only — never exposed to the network.
 * - Supports optional `BRIDGE_TOKEN` authentication: the first message
 *   from every connecting client must be `{type:"auth", token:"<TOKEN>"}`.
 *   Unauthenticated clients are disconnected after 5 s.
 */

import { WebSocketServer, WebSocket } from 'ws';
import { WhatsAppClient } from './bridge_whatsapp.js';

// ---------------------------------------------------------------------------
// Protocol types
// ---------------------------------------------------------------------------

/** Payload the Python client sends to dispatch a WhatsApp message. */
interface SendCommand {
  type: 'send';
  to: string;
  text: string;
}

/** Every frame the server broadcasts to connected Python clients. */
interface BridgeMessage {
  type: 'message' | 'status' | 'qr' | 'error' | 'sent';
  [key: string]: unknown;
}

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

/** Milliseconds before an unauthenticated client is dropped. */
const AUTH_TIMEOUT_MS = 5_000;

/** Interval (ms) between WebSocket ping frames for keep-alive. */
const PING_INTERVAL_MS = 30_000;

// ---------------------------------------------------------------------------
// BridgeServer
// ---------------------------------------------------------------------------

export class BridgeServer {
  private wss: WebSocketServer | null = null;
  private wa: WhatsAppClient | null = null;
  private clients: Set<WebSocket> = new Set();
  private pingTimer: ReturnType<typeof setInterval> | null = null;

  constructor(
    private readonly port: number,
    private readonly authDir: string,
    private readonly token?: string,
  ) {}

  // -----------------------------------------------------------------------
  // Lifecycle
  // -----------------------------------------------------------------------

  /** Start the WS server, initialise the WhatsApp client, and begin
   *  accepting connections. */
  async start(): Promise<void> {
    this.wss = new WebSocketServer({ host: '127.0.0.1', port: this.port });
    console.log(`Bridge server listening on ws://127.0.0.1:${this.port}`);
    if (this.token) console.log('Token authentication enabled');

    // Initialise the WhatsApp Web wrapper.
    this.wa = new WhatsAppClient({
      authDir: this.authDir,
      onMessage: (msg) => this.broadcast({ type: 'message', ...msg }),
      onQR: (qr) => this.broadcast({ type: 'qr', qr }),
      onStatus: (status) => this.broadcast({ type: 'status', status }),
    });

    // Handle new WS connections.
    this.wss.on('connection', (ws) => this.onConnection(ws));

    // Global error handler for the WS server itself.
    this.wss.on('error', (err) => {
      console.error('[BridgeServer] Server-level error:', err.message);
    });

    // Periodically ping clients to detect stale connections.
    this.startPingLoop();

    // Connect to WhatsApp Web (blocking until first open/close event).
    await this.wa.connect();
  }

  /** Gracefully shut down the server and all connections. */
  async stop(): Promise<void> {
    this.stopPingLoop();

    for (const client of this.clients) {
      client.close(1000, 'Server shutting down');
    }
    this.clients.clear();

    if (this.wss) {
      this.wss.close();
      this.wss = null;
    }

    if (this.wa) {
      await this.wa.disconnect();
      this.wa = null;
    }
  }

  // -----------------------------------------------------------------------
  // Connection handling
  // -----------------------------------------------------------------------

  /** Process a new incoming WebSocket connection. */
  private onConnection(ws: WebSocket): void {
    if (this.token) {
      // Require authentication within AUTH_TIMEOUT_MS.
      const timeout = setTimeout(() => {
        ws.close(4001, 'Auth timeout');
      }, AUTH_TIMEOUT_MS);

      ws.once('message', (data) => {
        clearTimeout(timeout);
        try {
          const msg = JSON.parse(data.toString());
          if (msg.type === 'auth' && msg.token === this.token) {
            console.log('Python client authenticated');
            this.setupClient(ws);
          } else {
            ws.close(4003, 'Invalid token');
          }
        } catch {
          ws.close(4003, 'Invalid auth message');
        }
      });
    } else {
      console.log('Python client connected (no auth required)');
      this.setupClient(ws);
    }
  }

  /** Register event handlers for an authenticated client. */
  private setupClient(ws: WebSocket): void {
    this.clients.add(ws);
    console.log(`Active clients: ${this.clients.size}`);

    ws.on('message', async (data) => {
      try {
        const cmd = JSON.parse(data.toString()) as SendCommand;
        this.validateCommand(cmd);
        await this.handleCommand(cmd);
        ws.send(JSON.stringify({ type: 'sent', to: cmd.to }));
      } catch (error) {
        const errMsg = error instanceof Error ? error.message : String(error);
        console.error('[BridgeServer] Command error:', errMsg);
        ws.send(JSON.stringify({ type: 'error', error: errMsg }));
      }
    });

    ws.on('close', () => {
      console.log('Python client disconnected');
      this.clients.delete(ws);
      console.log(`Active clients: ${this.clients.size}`);
    });

    ws.on('error', (error) => {
      console.error('[BridgeServer] Client WS error:', error.message);
      this.clients.delete(ws);
    });

    // Respond to server-initiated pings.
    ws.on('pong', () => {
      // Connection is alive — nothing else to do.
    });
  }

  // -----------------------------------------------------------------------
  // Command handling
  // -----------------------------------------------------------------------

  /** Validate incoming command payload before processing. */
  private validateCommand(cmd: SendCommand): void {
    if (!cmd || typeof cmd !== 'object') {
      throw new Error('Invalid command: expected a JSON object');
    }
    if (cmd.type !== 'send') {
      throw new Error(`Unknown command type: '${cmd.type}'`);
    }
    if (!cmd.to || typeof cmd.to !== 'string') {
      throw new Error("Missing or invalid 'to' field");
    }
    if (!cmd.text || typeof cmd.text !== 'string') {
      throw new Error("Missing or invalid 'text' field");
    }
  }

  /** Execute a validated send command. */
  private async handleCommand(cmd: SendCommand): Promise<void> {
    if (!this.wa) {
      throw new Error('WhatsApp client is not connected');
    }
    await this.wa.sendMessage(cmd.to, cmd.text);
  }

  // -----------------------------------------------------------------------
  // Broadcasting
  // -----------------------------------------------------------------------

  /** Send *msg* to every connected client with an open socket. */
  private broadcast(msg: BridgeMessage): void {
    const payload = JSON.stringify(msg);
    for (const client of this.clients) {
      if (client.readyState === WebSocket.OPEN) {
        client.send(payload);
      }
    }
  }

  // -----------------------------------------------------------------------
  // Keep-alive
  // -----------------------------------------------------------------------

  /** Start periodic pings so we can detect dead clients. */
  private startPingLoop(): void {
    this.pingTimer = setInterval(() => {
      for (const client of this.clients) {
        if (client.readyState === WebSocket.OPEN) {
          client.ping();
        }
      }
    }, PING_INTERVAL_MS);
  }

  /** Stop the ping timer. */
  private stopPingLoop(): void {
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }
}
