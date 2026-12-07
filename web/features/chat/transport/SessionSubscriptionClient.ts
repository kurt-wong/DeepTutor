import { scopedUrl } from "@/lib/workspace-scope";

import {
  browserSocketFactory,
  SOCKET_CONNECTING,
  SOCKET_OPEN,
  type TurnSocket,
  type TurnSocketFactory,
} from "./socket";

export interface SessionSubscriptionEvent {
  type?: string;
  session_id?: string;
  metadata?: Record<string, unknown>;
}

export interface SessionSubscriptionOptions {
  sessionId: string;
  onEvent: (event: SessionSubscriptionEvent) => void;
  onStateChange?: (state: "connecting" | "connected" | "disconnected") => void;
  socketFactory?: TurnSocketFactory;
  url?: string;
}

const PROTOCOL_VERSION = "2.0";
const PING_INTERVAL_MS = 25_000;
const MAX_RECONNECT_MS = 30_000;

/**
 * Keeps one idle-session subscription open. Unlike TurnRuntimeClient this
 * client owns no turn; it only sends subscribe_session and forwards the
 * server's "session" notifications. The caller re-reads the stored Session on
 * each notification, so a dropped socket or event never loses data.
 */
export class SessionSubscriptionClient {
  private readonly options: SessionSubscriptionOptions;
  private socket: TurnSocket | null = null;
  private stopped = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private attempt = 0;

  constructor(options: SessionSubscriptionOptions) {
    this.options = options;
  }

  connect(): void {
    if (this.stopped || this.socket) return;
    const factory = this.options.socketFactory ?? browserSocketFactory;
    let socket: TurnSocket;
    try {
      socket = factory(this.options.url ?? scopedUrl("/ws"));
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.socket = socket;
    this.options.onStateChange?.("connecting");
    socket.addEventListener("open", () => {
      if (this.socket !== socket) return;
      this.attempt = 0;
      this.options.onStateChange?.("connected");
      socket.send(JSON.stringify({
        type: "subscribe_session",
        session_id: this.options.sessionId,
        after_seq: 0,
        protocol_version: PROTOCOL_VERSION,
      }));
      this.startPing(socket);
    });
    socket.addEventListener("message", (event) => {
      if (this.socket !== socket) return;
      try {
        const parsed = JSON.parse(String(event.data)) as SessionSubscriptionEvent;
        if (parsed?.type !== "session") return;
        if (parsed.session_id && parsed.session_id !== this.options.sessionId) return;
        this.options.onEvent(parsed);
      } catch {
        /* malformed frames are ignored; the persistent session remains truth */
      }
    });
    socket.addEventListener("close", () => {
      if (this.socket === socket) this.socket = null;
      this.stopPing();
      this.options.onStateChange?.("disconnected");
      this.scheduleReconnect();
    });
    socket.addEventListener("error", () => {
      // close follows; no separate handling needed.
    });
  }

  close(): void {
    this.stopped = true;
    this.clearReconnect();
    this.stopPing();
    const socket = this.socket;
    this.socket = null;
    if (socket) {
      try {
        if (socket.readyState === SOCKET_OPEN || socket.readyState === SOCKET_CONNECTING) {
          socket.send(JSON.stringify({
            type: "unsubscribe",
            session_id: this.options.sessionId,
            protocol_version: PROTOCOL_VERSION,
          }));
        }
      } catch {
        /* best effort */
      }
      try {
        socket.close();
      } catch {
        /* best effort */
      }
    }
  }

  private startPing(socket: TurnSocket): void {
    this.stopPing();
    this.pingTimer = setInterval(() => {
      if (this.socket !== socket || socket.readyState !== SOCKET_OPEN) return;
      try {
        socket.send(JSON.stringify({ type: "ping", protocol_version: PROTOCOL_VERSION }));
      } catch {
        /* close handler reconnects */
      }
    }, PING_INTERVAL_MS);
  }

  private stopPing(): void {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private scheduleReconnect(): void {
    if (this.stopped || this.reconnectTimer !== null) return;
    const delay = Math.min(MAX_RECONNECT_MS, 1_000 * 2 ** this.attempt);
    this.attempt = Math.min(this.attempt + 1, 5);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, delay);
  }

  private clearReconnect(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }
}
