"use client";

// Demo controls (seeding and clearing demo data) are only shown while the API
// reports demo mode. The API refuses these calls in any other case regardless.

import { useEffect, useState } from "react";
import { api } from "./api";

export function useDemoMode(): boolean {
  const [on, setOn] = useState(false);
  useEffect(() => {
    let current = true;
    api
      .health()
      .then((h) => current && setOn(h.demo_mode === true))
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, []);
  return on;
}
