"use client";

import { useEffect } from "react";
import { captureException } from "./lib/analytics";

export default function ErrorPage({ error, reset, unstable_retry }) {
  useEffect(() => {
    captureException(error, { boundary: "app_error" });
  }, [error]);

  const retry = unstable_retry || reset;

  return (
    <div className="app-shell">
      <main className="main-content" style={{ alignItems: "flex-start" }}>
        <section className="ingest-card" style={{ width: "100%" }}>
          <h2 style={{ fontSize: "24px", fontWeight: 800 }}>Something went wrong</h2>
          <p style={{ color: "var(--muted)" }}>
            An unexpected UI error occurred. This has been logged automatically.
          </p>
          <div>
            <button
              type="button"
              className="primary-btn"
              onClick={() => (retry ? retry() : window.location.reload())}
            >
              Try again
            </button>
          </div>
        </section>
      </main>
    </div>
  );
}
