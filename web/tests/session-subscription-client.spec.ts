import { afterEach, describe, expect, it, vi } from "vitest";

import {
  SessionSubscriptionClient,
  type SessionSubscriptionEvent,
} from "@/features/chat/transport/SessionSubscriptionClient";
import type { TurnSocket } from "@/features/chat/transport/socket";

class FakeSocket implements TurnSocket {
  readyState = 0;
  sent: string[] = [];
  closed = false;
  private listeners = new Map<string, ((event: { data: unknown }) => void)[]>();

  addEventListener(type: "open" | "message" | "close" | "error", listener: (event: { data: unknown }) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(listener);
    this.listeners.set(type, list);
  }

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.closed = true;
  }

  emit(type: "open" | "message" | "close" | "error", data: unknown = ""): void {
    for (const listener of this.listeners.get(type) ?? []) listener({ data });
  }
}

describe("SessionSubscriptionClient", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("subscribes on open and forwards matching session events", () => {
    const socket = new FakeSocket();
    const events: SessionSubscriptionEvent[] = [];
    const client = new SessionSubscriptionClient({
      sessionId: "s1",
      socketFactory: () => socket,
      onEvent: (event) => events.push(event),
    });
    client.connect();
    socket.readyState = 1;
    socket.emit("open");
    expect(JSON.parse(socket.sent[0])).toMatchObject({
      type: "subscribe_session",
      session_id: "s1",
    });

    socket.emit("message", JSON.stringify({ type: "session", session_id: "s1", metadata: { reason: "x" } }));
    socket.emit("message", JSON.stringify({ type: "session", session_id: "other", metadata: { reason: "y" } }));
    expect(events).toHaveLength(1);
    expect(events[0].session_id).toBe("s1");
    client.close();
    expect(socket.closed).toBe(true);
  });

  it("sends unsubscribe then closes", () => {
    const socket = new FakeSocket();
    const client = new SessionSubscriptionClient({
      sessionId: "s1",
      socketFactory: () => socket,
      onEvent: () => {},
    });
    client.connect();
    socket.readyState = 1;
    socket.emit("open");
    client.close();
    expect(JSON.parse(socket.sent[socket.sent.length - 1])).toMatchObject({
      type: "unsubscribe",
      session_id: "s1",
    });
  });
});
