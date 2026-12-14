"use client";

import { useEffect } from "react";
import { initAnalytics } from "./lib/analytics";

/** Client boundary that initializes PostHog analytics once on mount. */
export function AnalyticsProvider({ children }) {
  useEffect(() => {
    initAnalytics();
  }, []);

  return children;
}
