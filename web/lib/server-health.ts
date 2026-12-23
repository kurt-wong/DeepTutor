/**
 * Client-side readiness signal for the app shell.
 *
 * The Next proxy rewrites `/api/*` to the backend, so the browser can ask the
 * same origin and the auth gate does not interfere. A single failed probe is
 * ignored (disk blips are normal); the banner appears only after repeated
 * failures and disappears on the first healthy answer, so recovery is as fast
 * as the service itself.
 */

export const READINESS_POLL_MS = 15_000;
export const FAILURES_BEFORE_DEGRADED = 2;

export interface ReadinessSignal {
  failures: number;
  degraded: boolean;
}

export const INITIAL_READINESS: ReadinessSignal = { failures: 0, degraded: false };

/** Pure transition, so the debounce rule is testable without a DOM. */
export function nextReadinessState(
  state: ReadinessSignal,
  outcome: "ok" | "fail",
  threshold: number = FAILURES_BEFORE_DEGRADED,
): ReadinessSignal {
  if (outcome === "ok") {
    return { failures: 0, degraded: false };
  }
  const failures = state.failures + 1;
  return { failures, degraded: failures >= threshold };
}

export interface ReadinessProbeResult {
  outcome: "ok" | "fail";
  status?: number;
  reason?: string;
}

/**
 * Ask the backend whether it can serve conversations.
 *
 * `ok` means HTTP 2xx: the backend answers 503 with a machine-readable body when
 * its session store is not ready, so a 503 is a decisive "not now", not a
 * network error.
 */
export async function probeServerReadiness(
  fetcher: typeof fetch = fetch,
): Promise<ReadinessProbeResult> {
  try {
    const response = await fetcher("/api/health", {
      method: "GET",
      cache: "no-store",
      headers: { accept: "application/json" },
    });
    if (response.ok) {
      return { outcome: "ok", status: response.status };
    }
    let reason: string | undefined;
    try {
      const body = (await response.json()) as { reason?: string; status?: string };
      reason = body?.reason || body?.status;
    } catch {
      reason = undefined;
    }
    return { outcome: "fail", status: response.status, reason };
  } catch {
    return { outcome: "fail" };
  }
}
