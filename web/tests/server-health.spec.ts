import { describe, expect, it, vi } from "vitest";

import {
  FAILURES_BEFORE_DEGRADED,
  INITIAL_READINESS,
  nextReadinessState,
  probeServerReadiness,
} from "@/lib/server-health";

describe("server readiness signal", () => {
  it("stays hidden on a single failed probe", () => {
    const once = nextReadinessState(INITIAL_READINESS, "fail");
    expect(once.failures).toBe(1);
    expect(once.degraded).toBe(false);
  });

  it("shows after repeated failures", () => {
    let state = INITIAL_READINESS;
    for (let index = 0; index < FAILURES_BEFORE_DEGRADED; index += 1) {
      state = nextReadinessState(state, "fail");
    }
    expect(state.degraded).toBe(true);
  });

  it("clears on the first healthy answer", () => {
    const recovered = nextReadinessState({ failures: 5, degraded: true }, "ok");
    expect(recovered).toEqual({ failures: 0, degraded: false });
  });
});

describe("probeServerReadiness", () => {
  it("treats a 2xx as ready", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ready", ready: true }), { status: 200 }),
    );
    const result = await probeServerReadiness(fetcher as unknown as typeof fetch);
    expect(result.outcome).toBe("ok");
    expect(fetcher).toHaveBeenCalledWith("/api/health", expect.objectContaining({ cache: "no-store" }));
  });

  it("treats the backend's 503 as not ready and keeps the reason", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "not_ready", reason: "session_query" }), {
        status: 503,
      }),
    );
    const result = await probeServerReadiness(fetcher as unknown as typeof fetch);
    expect(result.outcome).toBe("fail");
    expect(result.status).toBe(503);
    expect(result.reason).toBe("session_query");
  });

  it("treats a network error as not ready", async () => {
    const fetcher = vi.fn().mockRejectedValue(new Error("offline"));
    const result = await probeServerReadiness(fetcher as unknown as typeof fetch);
    expect(result.outcome).toBe("fail");
    expect(result.status).toBeUndefined();
  });
});
