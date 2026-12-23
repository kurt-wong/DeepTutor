"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { AlertTriangle } from "lucide-react";
import {
  INITIAL_READINESS,
  READINESS_POLL_MS,
  nextReadinessState,
  probeServerReadiness,
  type ReadinessSignal,
} from "@/lib/server-health";

/**
 * A calm, self-clearing notice for "the service is up but conversations cannot
 * be opened". It deliberately says nothing about causes: the backend's
 * readiness payload already distinguishes a broken session store from a
 * coordination failure, and that detail belongs in logs, not in the UI.
 *
 * The first successful probe hides it, so a recovered service looks normal
 * again without the user reloading anything.
 */
export default function ServerReadinessBanner() {
  const { t } = useTranslation();
  const [signal, setSignal] = useState<ReadinessSignal>(INITIAL_READINESS);
  const signalRef = useRef(signal);
  signalRef.current = signal;

  const probe = useCallback(async () => {
    const result = await probeServerReadiness();
    setSignal((current) => nextReadinessState(current, result.outcome));
  }, []);

  useEffect(() => {
    let disposed = false;
    const tick = () => {
      if (disposed || document.visibilityState !== "visible") return;
      void probe();
    };
    void probe();
    const interval = window.setInterval(tick, READINESS_POLL_MS);
    document.addEventListener("visibilitychange", tick);
    return () => {
      disposed = true;
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [probe]);

  if (!signal.degraded) return null;

  return (
    <div
      role="alert"
      data-testid="server-readiness-banner"
      className="flex shrink-0 items-center gap-2 border-b border-[var(--border)] bg-[var(--destructive)]/10 px-3 py-1.5 text-[12px] text-[var(--foreground)]"
    >
      <AlertTriangle size={14} strokeWidth={1.8} className="text-[var(--destructive)]" />
      <span className="min-w-0 flex-1 truncate">
        {t("Couldn't reach the server. Please check your connection and retry.")}
      </span>
      <button
        type="button"
        onClick={() => void probe()}
        className="shrink-0 rounded border border-[var(--border)] px-2 py-0.5 text-[11px] hover:bg-[var(--muted)]"
      >
        {t("Retry")}
      </button>
    </div>
  );
}
