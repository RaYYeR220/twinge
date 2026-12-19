import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "Twinge — a test that can't feel the bug isn't a test",
  description:
    "Twinge runs a pull request's tests against the old code, plants realistic bugs in the changed lines, and suggests missing tests only after they have been run and verified.",
};

function Mark() {
  return (
    <svg className="mark" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M2 12h5l2.2-6 4.2 12 2.4-6H22" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <div className="container">
          <nav className="nav">
            <Link href="/" className="nav-brand">
              <Mark />
              twinge
            </Link>
            <div className="nav-links">
              <Link href="/try">Try a PR</Link>
              <Link href="/queue/tkem/cachetools">Queue</Link>
              <Link href="/eval">Eval</Link>
            </div>
          </nav>
        </div>
        {children}
        <footer style={{ borderTop: "1px solid var(--hair)", padding: "26px 0 40px", color: "var(--fg-faint)", fontSize: 13 }}>
          <div className="container spread">
            <span>Twinge — prove a pull request&apos;s tests before you trust them.</span>
            <span className="mono">
              model calls routed by Fireworks Nexus Auto · <Link href="/eval">numbers from results/*.json</Link>
            </span>
          </div>
        </footer>
      </body>
    </html>
  );
}
