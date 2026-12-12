import type { Metadata, Viewport } from "next";
import localFont from "next/font/local";
import "./globals.css";

// Design system fonts (UI redesign): IBM Plex Sans for Latin text, Noto Sans
// Devanagari for the bilingual Hindi labels shown throughout. Both are wired
// into the body font stack via CSS variables in globals.css. Self-hosted from
// the @fontsource packages (OFL-1.1) — no build- or run-time Google Fonts fetch.
const plexSans = localFont({
  variable: "--font-plex-sans",
  display: "swap",
  src: [
    { path: "../../node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-400-normal.woff2", weight: "400", style: "normal" },
    { path: "../../node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-500-normal.woff2", weight: "500", style: "normal" },
    { path: "../../node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-600-normal.woff2", weight: "600", style: "normal" },
    { path: "../../node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-700-normal.woff2", weight: "700", style: "normal" },
  ],
});

const notoDevanagari = localFont({
  variable: "--font-noto-devanagari",
  display: "swap",
  src: [
    { path: "../../node_modules/@fontsource/noto-sans-devanagari/files/noto-sans-devanagari-devanagari-400-normal.woff2", weight: "400", style: "normal" },
    { path: "../../node_modules/@fontsource/noto-sans-devanagari/files/noto-sans-devanagari-devanagari-500-normal.woff2", weight: "500", style: "normal" },
    { path: "../../node_modules/@fontsource/noto-sans-devanagari/files/noto-sans-devanagari-devanagari-600-normal.woff2", weight: "600", style: "normal" },
    { path: "../../node_modules/@fontsource/noto-sans-devanagari/files/noto-sans-devanagari-devanagari-700-normal.woff2", weight: "700", style: "normal" },
  ],
});

export const metadata: Metadata = {
  title: "Transport Sahayak — Guwahati, Assam",
  description: "Road Accident First Response — Proof of Concept",
  manifest: "/manifest.json",
  icons: {
    apple: "/icon-192.png",
    icon: [
      { url: "/icon-192.png", sizes: "192x192", type: "image/png" },
      { url: "/icon-512.png", sizes: "512x512", type: "image/png" },
    ],
  },
  appleWebApp: {
    capable: true,
    statusBarStyle: "black-translucent",
    title: "Sahayak",
  },
  other: {
    "mobile-web-app-capable": "yes",
    "msapplication-TileColor": "#dc2626",
  },
};

// viewportFit: "cover" lets the layout extend under notches so env(safe-area-
// inset-*) padding (used on the PWA home, auth landing, header + FAB) can keep
// content clear of the notch/home indicator in standalone mode.
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: "#dc2626",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${plexSans.variable} ${notoDevanagari.variable} h-full antialiased`}
    >
      <body className="h-full overflow-hidden">
        {children}
      </body>
    </html>
  );
}
