import { getSeverityEngineUrl } from "@/lib/severityEngineUrl";

// Server-only helper for the Python backend's INTERNAL endpoints
// (/internal/llm/*). Those endpoints are never routed by the public nginx proxy
// and additionally require BACKEND_INTERNAL_TOKEN, so the Novita key lives ONLY
// in the backend container — the web container never holds an AI credential.
export async function callBackendInternal<T>(
  path: string,
  body: unknown,
  timeoutMs = 9000,
): Promise<T | null> {
  try {
    const res = await fetch(`${getSeverityEngineUrl()}${path}`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-internal-token": process.env.BACKEND_INTERNAL_TOKEN ?? "",
      },
      body: JSON.stringify(body),
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok) return null;
    return (await res.json()) as T;
  } catch {
    return null;
  }
}
