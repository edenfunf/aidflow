import PortalNotFound from "@/components/PortalNotFound";

// Shown (with HTTP status 404) when a page below /p/<slug> calls notFound():
// today that is a case the API does not know or no longer publishes.
export default function NotFound() {
  return <PortalNotFound />;
}
