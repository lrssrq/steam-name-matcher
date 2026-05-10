import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Steam Name Matcher",
  description: "Match game names to Steam app IDs and generate bbcode links",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
