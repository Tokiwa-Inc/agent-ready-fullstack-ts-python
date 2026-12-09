import { HttpResponse } from "msw";
import type { SetupWorker } from "msw/browser";
import { http } from "@/mocks/http";
import {
  holdMockMoves,
  mockMovesFinish,
  mockMovesWaiting,
  mockNow,
  mockTimePasses,
} from "@/mocks/mock-clock";

export type MockMoves = {
  now: () => number;
  waiting: () => number;
  passes: (ms: number) => void;
  finish: () => void;
};

export type MockSeam = {
  worker: SetupWorker;
  http: typeof http;
  HttpResponse: typeof HttpResponse;
  moves: MockMoves;
};

export type MockSetup = (seam: MockSeam) => void;

declare global {
  interface Window {
    msw?: MockSeam;
    mockSetups?: MockSetup[];
  }
}

export function openTheMockSeam(worker: SetupWorker, movesHeld: boolean): void {
  if (movesHeld) holdMockMoves();
  const seam: MockSeam = {
    worker,
    http,
    HttpResponse,
    moves: {
      now: mockNow,
      waiting: mockMovesWaiting,
      passes: mockTimePasses,
      finish: mockMovesFinish,
    },
  };
  window.msw = seam;
  if (window.mockSetups === undefined) return;
  for (const setup of window.mockSetups) setup(seam);
}
