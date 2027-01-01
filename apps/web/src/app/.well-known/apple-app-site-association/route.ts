// Tells Apple which app may use this site's passkeys and open its links. Read when asked, so one image
// serves every environment. Apple fetches it without cookies and does not follow redirects.
export const dynamic = "force-dynamic";

// Only pages the app can show itself. Everything else, such as sign-in and connecting a service, stays in the browser.
// The first match wins, so the two pages an owner signs in the browser come before the rest of a task.
const BROWSER_ONLY = ["/tasks/*/policy", "/tasks/*/budget", "/automations/*/policy", "/automations/*/budget"];
const PAGES = ["/", "/live", "/profile", "/approvals", "/approvals/*", "/incidents", "/incidents/*", "/tasks/*", "/automations", "/automations/*", "/connections", "/store/*"];

export function GET() {
  const appIDs = (process.env.GLUONS_APPLE_APP_IDS || "").split(",").map(id => id.trim()).filter(id => /^[A-Z0-9]{10}\.[A-Za-z0-9.-]+$/.test(id));
  if (!appIDs.length) return Response.json({ error: "No Apple app is configured for this site." }, { status: 404 });
  return Response.json({
    applinks: { details: [{ appIDs, components: [
      ...BROWSER_ONLY.map(path => ({ "/": path, exclude: true })), ...PAGES.map(path => ({ "/": path }))] }] },
    webcredentials: { apps: appIDs },
  }, { headers: { "Cache-Control": "public, max-age=3600" } });
}
