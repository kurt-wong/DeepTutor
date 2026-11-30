import { afterEach, describe, expect, it, vi } from "vitest";

import { requireAuthenticatedRequest } from "@/lib/qcore-teach/require-auth";

const envKeys = ["AUTH_ENABLED", "DEEPTUTOR_AUTH_ENABLED", "QCORE_TEACH_ALLOW_ANON"] as const;
const original = Object.fromEntries(envKeys.map((key) => [key, process.env[key]]));

function restoreEnv() {
  for (const key of envKeys) {
    const value = original[key];
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
}

describe("qcore-teach authorization", () => {
  afterEach(() => {
    restoreEnv();
    vi.restoreAllMocks();
  });

  it("rejects a request with no cookie", async () => {
    process.env.AUTH_ENABLED = "true";
    const response = await requireAuthenticatedRequest(new Request("http://localhost/api/qcore-teach/bundle"));
    expect(response?.status).toBe(401);
  });

  it("fails closed when auth is disabled unless explicitly allowed", async () => {
    delete process.env.AUTH_ENABLED;
    delete process.env.DEEPTUTOR_AUTH_ENABLED;
    delete process.env.QCORE_TEACH_ALLOW_ANON;
    const response = await requireAuthenticatedRequest(
      new Request("http://localhost/api/qcore-teach/bundle", { headers: { cookie: "dt_token=a.b.c" } }),
    );
    expect(response?.status).toBe(401);
  });

  it("rejects a cookie the backend does not accept", async () => {
    process.env.AUTH_ENABLED = "true";
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 401 })));
    const response = await requireAuthenticatedRequest(
      new Request("http://localhost/api/qcore-teach/bundle", { headers: { cookie: "dt_token=a.b.c" } }),
    );
    expect(response?.status).toBe(401);
  });

  it("allows a cookie the backend verifies", async () => {
    process.env.AUTH_ENABLED = "true";
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
    const response = await requireAuthenticatedRequest(
      new Request("http://localhost/api/qcore-teach/bundle", { headers: { cookie: "dt_token=a.b.c" } }),
    );
    expect(response).toBeNull();
  });
});
