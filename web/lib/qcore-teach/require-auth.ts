import { NextResponse } from "next/server";

import { resolveBackendApiBase } from "@/lib/backend-runtime-config";

// Authorization for Next-owned routes that hold the TSC service token.
//
// The middleware only classifies the cookie shape; it does not verify the JWT
// signature. These routes therefore call the authoritative FastAPI auth
// boundary before doing any work. Fail closed: an unauthenticated or
// unverifiable request never receives a teaching bundle.
function authEnabled(): boolean {
  const values = [
    process.env.AUTH_ENABLED,
    process.env.DEEPTUTOR_AUTH_ENABLED,
  ];
  return values.some((value) => (value ?? "").trim().toLowerCase() === "true");
}

export async function requireAuthenticatedRequest(
  request: Request,
): Promise<NextResponse | null> {
  // In single-user local mode the backend intentionally has no login. That
  // mode must not become an anonymous production path: requiring an explicit
  // opt-in keeps the default fail-closed.
  if (!authEnabled() && process.env.QCORE_TEACH_ALLOW_ANON !== "true") {
    return NextResponse.json(
      { detail: "认证未启用；拍照讲题需要登录或显式本地匿名开关" },
      { status: 401, headers: { "cache-control": "no-store" } },
    );
  }

  const cookie = request.headers.get("cookie") ?? "";
  if (!/(?:^|;\s*)dt_token=/.test(cookie)) {
    return NextResponse.json(
      { detail: "未登录" },
      { status: 401, headers: { "cache-control": "no-store" } },
    );
  }

  let response: Response;
  try {
    response = await fetch(`${resolveBackendApiBase()}/api/auth/profile`, {
      headers: { cookie },
      cache: "no-store",
    });
  } catch (error) {
    return NextResponse.json(
      { detail: `认证服务不可达：${String(error)}` },
      { status: 503, headers: { "cache-control": "no-store" } },
    );
  }
  if (!response.ok) {
    return NextResponse.json(
      { detail: "登录状态无效" },
      { status: 401, headers: { "cache-control": "no-store" } },
    );
  }
  return null;
}
