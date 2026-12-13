(function (root) {
  const loopbackHosts = new Set(["localhost", "127.0.0.1", "::1"]);

  function normalizedHost(url) {
    return url.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  }

  function resolveCustomerApiBase(value, pageHref = root.location.href) {
    let apiUrl;
    let pageUrl;
    try {
      apiUrl = new URL(String(value || "").trim());
      pageUrl = new URL(pageHref);
    } catch {
      throw new Error("Enter a valid Bunivera API address.");
    }

    const apiHost = normalizedHost(apiUrl);
    const pageHost = normalizedHost(pageUrl);
    const apiLoopback = loopbackHosts.has(apiHost);
    const pageLoopback = loopbackHosts.has(pageHost);

    if (!["http:", "https:"].includes(apiUrl.protocol)
        || apiUrl.username || apiUrl.password || apiUrl.pathname !== "/"
        || apiUrl.search || apiUrl.hash) {
      throw new Error("Use an API origin only; credentials, paths and query strings are not allowed.");
    }
    if (apiUrl.protocol !== "https:" && !(apiLoopback && pageLoopback)) {
      throw new Error("Remote Bunivera API addresses must use HTTPS.");
    }
    if (apiHost !== pageHost) {
      throw new Error("The API must use this Bunivera hostname so the workspace session cookie stays same-site.");
    }
    if (!apiLoopback && apiUrl.origin !== pageUrl.origin) {
      throw new Error("Use the same HTTPS origin for the workspace and API.");
    }
    return apiUrl.origin;
  }

  root.resolveCustomerApiBase = resolveCustomerApiBase;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { resolveCustomerApiBase };
  }
})(typeof window !== "undefined" ? window : globalThis);
