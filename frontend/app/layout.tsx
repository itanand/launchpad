import type { Metadata } from "next";

import "./globals.css";

export const metadata: Metadata = {
  title: "Frappe Launchpad",
  description: "Automated Frappe/ERPNext server setup — 8848 Digital",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
