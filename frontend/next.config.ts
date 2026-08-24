import type { NextConfig } from "next";

const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8010";

const nextConfig: NextConfig = {
  // Two lockfiles exist (repo root + frontend/); pin the tracing root so Next
  // stops guessing and warning.
  outputFileTracingRoot: __dirname,
  experimental: {
    // The refine call runs the full match pipeline (LLM rerank + board-API
    // liveness) and can take 20-50s; the dev proxy's default 30s hangs up on
    // it mid-flight (ECONNRESET) while the backend finishes fine.
    proxyTimeout: 180_000,
  },
  // All /api/* traffic proxies to the FastAPI backend so the browser never
  // deals with CORS or a second origin during the demo. Override BACKEND_URL
  // when port 8000 is taken by another project.
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${BACKEND_URL}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
