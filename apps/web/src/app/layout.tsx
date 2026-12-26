import type { Metadata, Viewport } from "next";
import Console from "@/components/console";
import "./globals.css";
import "./workspace.css";
import "./business.css";
import "./gluons-app.css";
import "./team.css";
import "./readable.css";

export const metadata: Metadata = {
  title: "Gluons — Your business, in motion",
  description: "One place to discover, approve and supervise your business automations.",
  manifest: "/manifest.webmanifest",
  applicationName: "Gluons",
  icons: { icon: "/icon.svg", apple: "/apple-touch-icon.png" },
  appleWebApp: { capable: true, title: "Gluons", statusBarStyle: "default" },
};
export const viewport: Viewport = { width: "device-width", initialScale: 1, themeColor: "#F5F6F3" };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body><Console />{children}</body></html>;
}
