const backendUrl = process.env.BACKEND_URL || "http://127.0.0.1:8000";
const customerApiUrl = process.env.CUSTOMER_API_URL || "http://estimation-api:8000";
const customerWorkspaceUrl = process.env.CUSTOMER_WORKSPACE_URL || "http://knowledge-workspace:8502";

/** @type {import("next").NextConfig} */
const nextConfig = {
  output: "standalone",
  async rewrites() {
    return [
      {
        source: "/workspace",
        destination: `${customerWorkspaceUrl}/knowledge.html`,
      },
      {
        source: "/knowledge.css",
        destination: `${customerWorkspaceUrl}/knowledge.css`,
      },
      {
        source: "/knowledge.js",
        destination: `${customerWorkspaceUrl}/knowledge.js`,
      },
      {
        source: "/customer_api_security.js",
        destination: `${customerWorkspaceUrl}/customer_api_security.js`,
      },
      {
        source: "/api/v1/customer-knowledge",
        destination: `${customerApiUrl}/api/v1/customer-knowledge`,
      },
      {
        source: "/api/v1/customer-knowledge/:path*",
        destination: `${customerApiUrl}/api/v1/customer-knowledge/:path*`,
      },
      {
        source: "/api/:path*",
        destination: `${backendUrl}/api/:path*`,
      },
      {
        source: "/healthz",
        destination: `${backendUrl}/healthz`,
      },
    ];
  },
};

export default nextConfig;
