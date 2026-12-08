import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ApiError, Held, Unreached } from "@/api/client";
import { Failed } from "@/components/primitives/failed";

const REFUSED = { status: 503, requestId: null, retryAfterSeconds: 5 };

describe("Failed", () => {
  it.each([
    [
      "the server's words",
      new ApiError("GET /tasks failed", { ...REFUSED, said: "The service is busy" }),
      "The service is busy",
    ],
    [
      "the words of the refusal that started a hold",
      new Held("GET /tasks was not sent", { ...REFUSED, said: "The service is busy" }),
      "The service is busy",
    ],
    [
      "its own words when the server said none",
      new ApiError("GET /tasks failed with 502", { ...REFUSED, said: null }),
      "Something went wrong",
    ],
    [
      "its own words for a request that never arrived",
      new Unreached("GET /tasks did not reach the server"),
      "The service cannot be reached",
    ],
    [
      "its own words for any other error",
      new TypeError("tasks.map is not a function"),
      "Something went wrong",
    ],
  ])("draws %s", (_what, error, said) => {
    render(<Failed error={error} />);

    expect(screen.getByRole("alert")).toHaveTextContent(said);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
