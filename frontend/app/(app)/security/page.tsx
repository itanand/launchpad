import { redirect } from "next/navigation";

/** Phase 19's Security page now lives in Shield (Phase 20, D30). Old links and bookmarks still work. */
export default function SecurityRedirect() {
  redirect("/shield/servers");
}
