import { API_BASE_URL } from "@/api/base";
import type { Changes } from "@/api/changes";

function framesOf(buffer: string): { frames: string[]; rest: string } {
  const parts = buffer.split("\n\n");
  return { frames: parts.slice(0, -1), rest: parts.at(-1) ?? "" };
}

function dataOf(frame: string): string {
  return frame
    .split("\n")
    .filter((line) => line.startsWith("data: "))
    .map((line) => line.slice("data: ".length))
    .join("\n");
}

async function streamed(after: number, changed: (changes: Changes) => void, signal: AbortSignal) {
  const response = await fetch(`${API_BASE_URL}/changes?after=${after}`, {
    signal,
    headers: { accept: "text/event-stream" },
  });
  if (!response.ok || response.body === null) {
    throw new Error(`GET /changes answered ${response.status}`);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    const { frames, rest } = framesOf(buffer + value);
    buffer = rest;
    for (const frame of frames) {
      const data = dataOf(frame);
      if (data !== "") changed(JSON.parse(data) as Changes);
    }
  }
}

export function followChanges(after: number, changed: (changes: Changes) => void): () => void {
  const controller = new AbortController();
  streamed(after, changed, controller.signal).catch((failure: unknown) => {
    if (!controller.signal.aborted) throw failure;
  });
  return () => controller.abort();
}
