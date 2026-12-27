// The browser timeout need not include time spent waiting for permission.
// Ignore late callbacks once the reporter has picked a point manually.
export function requestLocation(
  geo: Pick<Geolocation, "getCurrentPosition"> | undefined,
  done: (coords: GeolocationCoordinates | null) => void,
  timeout = 12000
) {
  let active = true;
  const timer = setTimeout(() => finish(null), timeout);
  function cancel() {
    active = false;
    clearTimeout(timer);
  }
  function finish(coords: GeolocationCoordinates | null) {
    if (!active) return;
    cancel();
    done(coords);
  }
  try {
    if (geo) geo.getCurrentPosition(
      (position) => finish(position.coords), () => finish(null),
      { enableHighAccuracy: true, timeout, maximumAge: 30000 }
    );
    else finish(null);
  } catch {
    finish(null);
  }
  return cancel;
}
