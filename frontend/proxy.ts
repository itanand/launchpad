import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE } from "@/lib/api";

// Cheap redirect for logged-out users. The backend still authorizes every request;
// this only decides whether to show the login page.
export function proxy(request: NextRequest) {
  const hasSession = request.cookies.has(SESSION_COOKIE);
  const { pathname } = request.nextUrl;

  if (!hasSession && pathname !== "/login") {
    const url = request.nextUrl.clone();
    url.pathname = "/login";
    url.search = pathname === "/" ? "" : `?next=${encodeURIComponent(pathname)}`;
    return NextResponse.redirect(url);
  }
  return NextResponse.next();
}

export const config = {
  // Skip API proxying, Next internals and static files.
  matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"],
};
