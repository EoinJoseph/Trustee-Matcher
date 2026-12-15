import type { Metadata } from "next";
// Type system (see the Trustee Matcher design system): a sharp grotesque
// for display, a warm humanist grotesque for reading, a mono for charity
// numbers, money and timestamps. Self-hosted from npm (Fontsource) so the
// build never has to reach Google Fonts.
import "@fontsource/schibsted-grotesk/600.css";
import "@fontsource/schibsted-grotesk/700.css";
import "@fontsource/schibsted-grotesk/800.css";
import "@fontsource/hanken-grotesk/400.css";
import "@fontsource/hanken-grotesk/500.css";
import "@fontsource/hanken-grotesk/600.css";
import "@fontsource/hanken-grotesk/700.css";
import "@fontsource/ibm-plex-mono/500.css";
import "./globals.css";

export const metadata: Metadata = {
  title: "Trustee Matcher — Trustees Unlimited",
  description: "AI-assisted trustee matching for the Step on Board programme.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en-GB">
      <body>{children}</body>
    </html>
  );
}
