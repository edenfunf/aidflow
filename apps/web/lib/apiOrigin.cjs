"use strict";

// Both the browser and the CSP use this origin. An invalid explicit setting
// should fail the build before any passwords or citizen reports can be sent.
function apiOrigin(value) {
  const raw = (value || "").trim();
  if (!raw) return "";
  const error = new Error("NEXT_PUBLIC_API_BASE_URL must be an HTTPS origin (HTTP only on loopback)");
  if (!/^https?:\/\/[a-z0-9.-]+(?::\d{1,5})?\/?$/i.test(raw)) throw error;
  let url;
  try {
    url = new URL(raw);
  } catch {
    throw error;
  }
  if (url.port === "0" || !url.hostname.split(".").every((part) => /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(part))) throw error;
  if (url.protocol === "http:" && !["localhost", "127.0.0.1"].includes(url.hostname)) throw error;
  return url.origin;
}

module.exports = { apiOrigin };
