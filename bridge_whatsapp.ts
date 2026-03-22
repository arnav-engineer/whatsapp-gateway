/**
 * bridge_whatsapp.ts
 * ~~~~~~~~~~~~~~~~~~
 *
 * Wrapper around `@whiskeysockets/baileys` that manages a single
 * WhatsApp Web session.  Handles QR login, reconnection with
 * exponential back-off, and message extraction for the bridge.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */
import {
  DisconnectReason,
  useMultiFileAuthState,
  fetchLatestBaileysVersion,
  makeCacheableSignalKeyStore,
  extractMessageContent as baileysExtractMessageContent,
  makeWASocket,
} from '@whiskeysockets/baileys';

import { Boom } from '@hapi/boom';
import qrcode from 'qrcode-terminal';
import { pino } from 'pino';
import chalk from 'chalk';

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------

/** Semantic version surfaced in the WhatsApp browser field. */
const VERSION = '0.2.0';

/** Base delay (ms) before attempting reconnection. */
const RECONNECT_BASE_MS = 5_000;

/** Maximum reconnection delay (ms) — caps exponential back-off. */
const RECONNECT_MAX_MS = 60_000;

// ---------------------------------------------------------------------------
// Public types
// ---------------------------------------------------------------------------

/** Normalised representation of an inbound WhatsApp message. */
export interface InboundMessage {
  id: string;
  sender: string;
  pushName?: string;
  content: string;
  timestamp: number;
}

/** Options required to construct a {@link WhatsAppClient}. */
export interface WhatsAppClientOptions {
  /** Directory where Baileys stores multi-device auth state. */
  authDir: string;
  /** Called for every new inbound message (text or media placeholder). */
  onMessage: (msg: InboundMessage) => void;
  /** Called when a QR code needs scanning. */
  onQR: (qr: string) => void;
  /** Called on connection-level status changes (e.g. "connected"). */
  onStatus: (status: string) => void;
}

// ---------------------------------------------------------------------------
// WhatsApp Client
// ---------------------------------------------------------------------------

export class WhatsAppClient {
  private sock: any = null;
  private options: WhatsAppClientOptions;
  private reconnecting = false;
  private reconnectDelay = RECONNECT_BASE_MS;

  constructor(options: WhatsAppClientOptions) {
    this.options = options;
  }

  // -----------------------------------------------------------------------
  // Connection lifecycle
  // -----------------------------------------------------------------------

  /** Initialise the WhatsApp Web socket and register event listeners. */
  async connect(): Promise<void> {
    const logger = pino({
      level: process.env.LOG_LEVEL ?? 'warn',
      transport: {
        target: 'pino-pretty',
        options: { colorize: true },
      },
    });

    const { state, saveCreds } = await useMultiFileAuthState(
      this.options.authDir,
    );
    const { version } = await fetchLatestBaileysVersion();

    console.log(
      chalk.blue(`[WhatsApp] Using Baileys version: ${version.join('.')}`),
    );

    this.sock = makeWASocket({
      auth: {
        creds: state.creds,
        keys: makeCacheableSignalKeyStore(state.keys, logger as any),
      },
      version,
      logger,
      printQRInTerminal: false,
      browser: ['whatsapp-gateway', 'cli', VERSION],
      syncFullHistory: false,
      markOnlineOnConnect: false,
    });

    // Guard: attach a low-level WS error handler if exposed by Baileys.
    if (this.sock.ws && typeof this.sock.ws.on === 'function') {
      this.sock.ws.on('error', (err: Error) => {
        console.error(chalk.red('[WhatsApp] Low-level WS error:'), err.message);
      });
    }

    // ----- Connection status updates ------------------------------------

    this.sock.ev.on('connection.update', async (update: any) => {
      const { connection, lastDisconnect, qr } = update;

      if (qr) {
        console.log(
          '\n' +
            chalk.bgWhite.black(' SCAN ME ') +
            chalk.white(' Scan this QR code with WhatsApp:\n'),
        );
        qrcode.generate(qr, { small: true });
        this.options.onQR(qr);
      }

      if (connection === 'close') {
        const statusCode = (lastDisconnect?.error as Boom)?.output?.statusCode;
        const shouldReconnect = statusCode !== DisconnectReason.loggedOut;

        console.log(
          chalk.red(
            `[WhatsApp] Connection closed. Status: ${statusCode ?? 'N/A'}, ` +
              `Reconnect: ${shouldReconnect}`,
          ),
        );
        this.options.onStatus('disconnected');

        if (shouldReconnect && !this.reconnecting) {
          this.reconnecting = true;
          console.log(
            chalk.yellow(
              `[WhatsApp] Reconnecting in ${this.reconnectDelay / 1000}s…`,
            ),
          );
          setTimeout(() => {
            this.reconnecting = false;
            this.connect();
          }, this.reconnectDelay);

          // Exponential back-off, capped.
          this.reconnectDelay = Math.min(
            this.reconnectDelay * 2,
            RECONNECT_MAX_MS,
          );
        }
      } else if (connection === 'open') {
        // Reset back-off on successful connection.
        this.reconnectDelay = RECONNECT_BASE_MS;
        console.log(chalk.green('✅ WhatsApp Connected Successfully'));
        this.options.onStatus('connected');
      }
    });

    // ----- Credential persistence ---------------------------------------

    this.sock.ev.on('creds.update', saveCreds);

    // ----- Incoming messages --------------------------------------------

    this.sock.ev.on(
      'messages.upsert',
      async ({ messages, type }: { messages: any[]; type: string }) => {
        // Only process real-time ("notify") messages.
        if (type !== 'notify') return;

        for (const msg of messages) {
          // Skip own messages and status broadcasts.
          if (msg.key.fromMe) continue;
          if (msg.key.remoteJid === 'status@broadcast') continue;

          const unwrapped = baileysExtractMessageContent(msg.message);
          if (!unwrapped) continue;

          const content = this.getTextContent(unwrapped);
          if (!content) continue;

          // Normalise timestamp: Baileys may return seconds or ms.
          const rawTs = msg.messageTimestamp;
          const timestamp =
            typeof rawTs === 'number'
              ? rawTs
              : typeof rawTs === 'object' && rawTs !== null
                ? Number(rawTs)
                : Math.floor(Date.now() / 1000);

          this.options.onMessage({
            id: msg.key.id ?? '',
            sender: msg.key.remoteJid ?? '',
            pushName: msg.pushName ?? '',
            content,
            timestamp,
          });
        }
      },
    );
  }

  // -----------------------------------------------------------------------
  // Text extraction
  // -----------------------------------------------------------------------

  /**
   * Attempt to extract human-readable text from an unwrapped Baileys
   * message object.  Returns `null` for unsupported message types.
   */
  private getTextContent(message: any): string | null {
    if (message.conversation) return message.conversation;
    if (message.extendedTextMessage?.text) return message.extendedTextMessage.text;
    if (message.imageMessage) return message.imageMessage.caption || '[Image]';
    if (message.videoMessage) return message.videoMessage.caption || '[Video]';
    if (message.documentMessage)
      return message.documentMessage.caption || '[Document]';
    if (message.audioMessage) return '[Voice Message]';
    if (message.stickerMessage) return '[Sticker]';
    if (message.locationMessage) return '[Location]';
    if (message.contactMessage) return '[Contact]';
    if (message.liveLocationMessage) return '[Live Location]';
    if (message.pollCreationMessage) return '[Poll]';
    return null;
  }

  // -----------------------------------------------------------------------
  // Outbound messaging
  // -----------------------------------------------------------------------

  /** Send a text message to the given JID via the active socket. */
  async sendMessage(to: string, text: string): Promise<void> {
    if (!this.sock) {
      throw new Error('WhatsAppClient: not connected — cannot send message');
    }
    await this.sock.sendMessage(to, { text });
  }

  // -----------------------------------------------------------------------
  // Graceful shutdown
  // -----------------------------------------------------------------------

  /** Close the WhatsApp Web socket cleanly. */
  async disconnect(): Promise<void> {
    if (this.sock) {
      this.sock.end(undefined);
      this.sock = null;
    }
  }
}
