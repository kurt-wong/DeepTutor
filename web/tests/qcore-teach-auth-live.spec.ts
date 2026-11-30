import { afterEach, describe, expect, it, vi } from "vitest";

import { requireAuthenticatedRequest } from "@/lib/qcore-teach/require-auth";

const liveCookie = process.env.TEST_REAL_COOKIE ?? "";
const envKeys = ["AUTH_ENABLED", "DEEPTUTOR_AUTH_ENABLED", "QCORE_TEACH_ALLOW_ANON"] as const;
const original = Object.fromEntries(envKeys.map((key) => [key, process.env[key]]));

function restoreEnv() {
  for (const key of envKeys) {
    const value = original[key];
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
}

// This spec is skipped unless a real isolated backend cookie is supplied.
describe.skipIf(!liveCookie)("qcore-teach authorization against a live backend", () => {
  afterEach(() => {
    restoreEnv();
    vi.restoreAllMocks();
  });

  it("accepts a real login cookie", async () => {
    process.env.AUTH_ENABLED = "true";
    const response = await requireAuthenticatedRequest(
      new Request("http://localhost/api/qcore-teach/bundle", {
        headers: { cookie: `dt_token=${liveCookie}` },
      }),
    );
    expect(response).toBeNull();
  });

  it("rejects a forged cookie", async () => {
    process.env.AUTH_ENABLED = "true";
    const response = await requireAuthenticatedRequest(
      new Request("http://localhost/api/qcore-teach/bundle", {
        headers: { cookie: "dt_token=a.b.c" },
      }),
    );
    expect(response?.status).toBe(401);
  });
});
