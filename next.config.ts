import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-hosted container build (deploy/web.Dockerfile): a minimal standalone
  // server.js + traced node_modules.
  output: "standalone",
  poweredByHeader: false,
};

export default nextConfig;
