// Starts a fresh build of the addon once a day.
// DEPLOY_HOOK is a secret, set in the Cloudflare dashboard. Never put it here.
export default {
  async scheduled(event, env) {
    if (!env.DEPLOY_HOOK) throw new Error("DEPLOY_HOOK secret is missing");
    const res = await fetch(env.DEPLOY_HOOK, { method: "POST" });
    if (!res.ok) throw new Error(`Deploy hook failed: HTTP ${res.status}`);
  },
};
