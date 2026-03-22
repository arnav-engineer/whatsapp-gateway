#!/usr/bin/env node
/**
 * bridge_index.ts
 * ~~~~~~~~~~~~~~~
 *
 * Entry-point for the WhatsApp Gateway Bridge Server.
 *
 * Configuration (environment variables)
 * -------------------------------------
 * - `BRIDGE_PORT`  — WebSocket port (default: 3001)
 * - `AUTH_DIR`     — Baileys auth-state directory
 *                    (default: ~/.whatsapp-gateway/auth)
 * - `BRIDGE_TOKEN` — Optional auth token; if set, Python clients must
 *                    send `{type:"auth", token:"<TOKEN>"}` on connect.
 * - `LOG_LEVEL`    — Pino log level for the Baileys logger
 *                    (default: "warn")
 */

// Polyfill `crypto` for Baileys when running in ESM / older Node builds.
import { webcrypto } from 'crypto';
if (!globalThis.crypto) {
  (globalThis as any).crypto = webcrypto;
}

import { BridgeServer } from './bridge_server.js';
import { homedir } from 'os';
import { join } from 'path';
import chalk from 'chalk';

// ---------------------------------------------------------------------------
// Configuration (env → validated constants)
// ---------------------------------------------------------------------------

const DEFAULT_PORT = 3001;
const rawPort = process.env.BRIDGE_PORT;
const PORT: number = rawPort ? parseInt(rawPort, 10) : DEFAULT_PORT;

// Validate the parsed port.
if (Number.isNaN(PORT) || PORT < 1 || PORT > 65535) {
  console.error(
    chalk.red(`Invalid BRIDGE_PORT "${rawPort}" — must be 1–65535.`),
  );
  process.exit(1);
}

const AUTH_DIR: string =
  process.env.AUTH_DIR || join(homedir(), '.whatsapp-gateway', 'auth');

const TOKEN: string | undefined = process.env.BRIDGE_TOKEN || undefined;

// ---------------------------------------------------------------------------
// Banner
// ---------------------------------------------------------------------------

console.clear();
console.log(chalk.cyan('┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓'));
console.log(
  chalk.cyan('┃') +
    chalk.bold.green('       WHATSAPP GATEWAY BRIDGE SERVER         ') +
    chalk.cyan('┃'),
);
console.log(chalk.cyan('┣━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┫'));
console.log(
  chalk.cyan('┃') +
    `  Port : ${chalk.yellow(String(PORT).padEnd(36))} ` +
    chalk.cyan('┃'),
);
console.log(
  chalk.cyan('┃') +
    `  Auth : ${chalk.yellow(AUTH_DIR.slice(0, 36).padEnd(36))} ` +
    chalk.cyan('┃'),
);
console.log(
  chalk.cyan('┃') +
    `  Token: ${chalk.yellow((TOKEN ? 'ENABLED' : 'DISABLED').padEnd(36))} ` +
    chalk.cyan('┃'),
);
console.log(chalk.cyan('┗━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n'));

// ---------------------------------------------------------------------------
// Server lifecycle
// ---------------------------------------------------------------------------

const server = new BridgeServer(PORT, AUTH_DIR, TOKEN);

/** Shared shutdown handler for SIGINT / SIGTERM. */
async function shutdown(signal: string): Promise<void> {
  console.log(chalk.yellow(`\n[${signal}] Shutting down gracefully…`));
  await server.stop();
  process.exit(0);
}

process.on('SIGINT', () => shutdown('SIGINT'));
process.on('SIGTERM', () => shutdown('SIGTERM'));

// Catch unhandled promise rejections so the process doesn't crash silently.
process.on('unhandledRejection', (reason) => {
  console.error(chalk.red('[unhandledRejection]'), reason);
});

server.start().catch((error) => {
  console.error(chalk.red('Failed to start bridge:'), error);
  process.exit(1);
});
