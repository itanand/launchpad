import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE } from "@/lib/api";

const PUBLIC_PATHS = new Set(["/", "/login"]);

// Cheap redirects based on the presence of the session cookie. The backend still
// authorizes every request; this only decides which page to show.
export function proxy(request: NextRequest) {
  const hasSession = request.cookies.has(SESSION_COOKIE);
  const { pathname } = request.nextUrl;

  if (!hasSession && !PUBLIC_PATHS.has(pathname)) {
    const url = request.nextUrl.clone();
    url.pathname = "/login";
    url.search = `?next=${encodeURIComponent(pathname)}`;
    return NextResponse.redirect(url);
  }
  if (hasSession && pathname === "/login") {
    const url = request.nextUrl.clone();
    url.pathname = "/dashboard";
    url.search = "";
    return NextResponse.redirect(url);
  }
  return NextResponse.next();
}

export const config = {
  // Skip API proxying, Next internals and static files (incl. the favicon and app icons).
  matcher: ["/((?!api|_next/static|_next/image|favicon.ico|icon.svg|apple-icon.png).*)"],
};
