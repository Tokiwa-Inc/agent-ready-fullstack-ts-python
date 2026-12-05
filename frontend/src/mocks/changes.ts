import { HttpResponse, http } from "msw";
import { API_BASE_URL } from "@/api/base";
import { follow } from "@/mocks/ledger";

const encoder = new TextEncoder();

export const changeHandlers = [
  http.get(`${API_BASE_URL}/changes`, ({ request }) => {
    const after = Number(new URL(request.url).searchParams.get("after"));
    let unfollow = () => undefined as unknown;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        unfollow = follow(after, (changes) =>
          controller.enqueue(encoder.encode(`data: ${JSON.stringify(changes)}\n\n`)),
        );
        request.signal.addEventListener("abort", () => {
          unfollow();
          controller.close();
        });
      },
      cancel() {
        unfollow();
      },
    });
    return new HttpResponse(body, { headers: { "content-type": "text/event-stream" } });
  }),
];
