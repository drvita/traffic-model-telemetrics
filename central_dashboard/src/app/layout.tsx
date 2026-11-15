import type { Metadata, Viewport } from "next";
import "./globals.css";
import { ServiceWorkerRegistrar } from "@/components/ServiceWorkerRegistrar";

export const metadata: Metadata = {
  title: "Rec-Cam Central Monitor | Consola HITL 24/7",
  description:
    "Consola operativa PWA para monitoreo de alertas edge_client en tiempo real, evaluación HITL y aprovisionamiento de clientes.",
  manifest: "/manifest.webmanifest",
  icons: {
    icon: "/icon-192.svg",
    apple: "/icon-192.svg",
  },
};

export const viewport: Viewport = {
  themeColor: "#090d16",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="es" className="dark">
      <body className="min-h-screen bg-[#090d16] text-[#e6ebf5] antialiased selection:bg-red-500/30 selection:text-red-100">
        <ServiceWorkerRegistrar />
        {children}
      </body>
    </html>
  );
}
