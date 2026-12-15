"use client";

import posthog from "posthog-js";

let initialized = false;

/** Get or create a persistent browser user ID shared with API auth. */
export function getOrCreateUserId() {
  if (typeof window === "undefined") return null;

  let userId = localStorage.getItem("rag_user_id");
  if (!userId) {
    userId = "user_" + Math.random().toString(36).slice(2, 10);
    localStorage.setItem("rag_user_id", userId);
  }
  return userId;
}

/** Initialize PostHog once in the browser via the /ph proxy. */
export function initAnalytics() {
  if (typeof window === "undefined" || initialized) return;

  const token = process.env.NEXT_PUBLIC_POSTHOG_PROJECT_TOKEN;
  if (!token) return;

  const host = process.env.NEXT_PUBLIC_POSTHOG_HOST || "https://us.i.posthog.com";
  const uiHost = host.includes("eu.") ? "https://eu.posthog.com" : "https://us.posthog.com";

  posthog.init(token, {
    api_host: "/ph",
    ui_host: uiHost,
    person_profiles: "always",
    capture_pageview: true,
    capture_pageleave: true,
    capture_exceptions: true,
  });

  const userId = getOrCreateUserId();
  if (userId) {
    posthog.identify(userId);
  }

  initialized = true;
}

/** Capture a custom analytics event safely (no-op if PostHog is not configured). */
export function trackEvent(eventName, properties = {}) {
  if (typeof window === "undefined" || !initialized) return;
  posthog.capture(eventName, properties);
}

/** Report a caught error or exception to PostHog Error Tracking. */
export function captureException(error, properties = {}) {
  if (typeof window === "undefined") return;
  if (!initialized) initAnalytics();
  if (!initialized) return;
  posthog.captureException(error, properties);
}
