import { type AnyHandler, getResponse, HttpResponse, http, RequestHandler } from "msw";
import { API_BASE_URL } from "@/api/base";
import { isPartPath } from "@/api/client";

type Part =
  | { kind: "answered"; status: number; headers: Record<string, string>; body: string }
  | { kind: "left"; reason: "not a part" | "timed out" };

async function partOf(
  path: string,
  version: string,
  reads: Request,
  handlers: RequestHandler[],
): Promise<Part> {
  if (!isPartPath(path)) {
    return { kind: "left", reason: "not a part" };
  }
  const url = new URL(`${API_BASE_URL}${path}`, reads.url);
  const headers = new Headers(reads.headers);
  headers.delete("if-none-match");
  if (version !== "") headers.set("if-none-match", version);
  const response = await getResponse(handlers, new Request(url, { headers }));
  if (response === undefined) {
    throw new Error(`no handler in src/mocks answers the part GET ${path}`);
  }
  if (response.type === "error") {
    return { kind: "left", reason: "timed out" };
  }
  const answered = Object.fromEntries(
    [...response.headers].filter(([name]) => name !== "content-length"),
  );
  return {
    kind: "answered",
    status: response.status,
    headers: answered,
    body: await response.text(),
  };
}

export function answersReads(handlersNow: () => readonly AnyHandler[]) {
  return http.get(`${API_BASE_URL}/reads`, async ({ request }) => {
    const asked = new URL(request.url).searchParams;
    const paths = asked.getAll("part");
    const versions = asked.getAll("version");
    if (versions.length > 0 && versions.length !== paths.length) {
      return HttpResponse.json(
        { detail: "The screen named a version for some of its reads and not for each" },
        { status: 422 },
      );
    }
    if (paths.length === 0) {
      return HttpResponse.json(
        { detail: [{ loc: ["query", "part"], msg: "Field required", type: "missing" }] },
        { status: 422 },
      );
    }
    const handlers = handlersNow().filter(
      (handler): handler is RequestHandler => handler instanceof RequestHandler,
    );
    const parts: Part[] = [];
    for (const [index, path] of paths.entries()) {
      const validator = versions.length === 0 ? "" : versions[index];
      if (validator === undefined) throw new Error(`GET /reads holds no version for ${path}`);
      parts.push(await partOf(path, validator, request, handlers));
    }
    return HttpResponse.json({ parts });
  });
}
