import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Nexus Agent OS — Control Plane & Visual Studio",
  description:
    "Local-first Durable Multi-Agent Operating System, Visual DAG Studio, Hybrid RRF Knowledge Graph, Universal MCP Hub, Runtime Guardrails, and Eval Arena.",
  icons: {
    icon: "/favicon.svg",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className="font-sans antialiased bg-canvas text-ink-primary min-h-screen">
        {children}
      </body>
    </html>
  );
}
