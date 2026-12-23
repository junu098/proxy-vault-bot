/**
 * Proxy Vault — Lightweight Anonymity Echo Worker (Cloudflare Workers Free Tier: 100k req/day)
 *
 * Returns client exit IP and ONLY proxy-relevant headers so the checker can accurately
 * classify Elite (L1), Anonymous (L2), and Transparent (L3) proxies in a single request.
 *
 * Deploy:
 *   cd worker && npx wrangler deploy
 * Then set ECHO_URL=https://<your-worker>.workers.dev in your bot environment.
 */

const INSPECT_HEADERS = [
  "x-forwarded-for",
  "via",
  "forwarded",
  "client-ip",
  "x-real-ip",
  "proxy-connection",
  "x-proxy-id",
  "x-originating-ip",
];

export default {
  async fetch(request) {
    const ip =
      request.headers.get("cf-connecting-ip") ||
      request.headers.get("true-client-ip") ||
      "";

    const headers = {};
    for (const name of INSPECT_HEADERS) {
      const val = request.headers.get(name);
      if (!val) continue;
      if (name === "x-real-ip" && val.trim() === ip.trim()) continue;
      headers[name] = val;
    }

    return new Response(JSON.stringify({ ip, headers }), {
      status: 200,
      headers: {
        "content-type": "application/json; charset=utf-8",
        "cache-control": "no-store",
      },
    });
  },
};
