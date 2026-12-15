"use client";

import { useEffect } from "react";
import { captureException } from "./lib/analytics";

export default function GlobalError({ error, reset, unstable_retry }) {
  useEffect(() => {
    captureException(error, { boundary: "global_error" });
  }, [error]);

  const retry = unstable_retry || reset;

  return (
    <html lang="en">
      <body style={{ fontFamily: "system-ui, sans-serif", padding: "32px", background: "#f7f9fa", color: "#1f3038" }}>
        <h2 style={{ marginBottom: "12px" }}>Something went wrong</h2>
        <p style={{ marginBottom: "20px", color: "#4a575f" }}>
          An unexpected application error occurred.
        </p>
        <button
          type="button"
          onClick={() => (retry ? retry() : window.location.reload())}
          style={{
            background: "#0d7480",
            color: "#ffffff",
            border: "none",
            padding: "12px 20px",
            borderRadius: "4px",
            cursor: "pointer",
            fontWeight: 600,
          }}
        >
          Try again
        </button>
      </body>
    </html>
  );
}
