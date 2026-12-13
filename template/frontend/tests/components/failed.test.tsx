import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiError, Held, Unreached } from "@/api/client";
import { failureText } from "@/api/failure-text";
import { Failed } from "@/components/primitives/failed";
import { LocalRefusal } from "@/lib/local-refusal";

const REFUSED = { status: 503, requestId: null, retryAfterSeconds: 5 };

describe("Failed", () => {
  it("only retries a read on request and does not submit the enclosing form", async () => {
    const user = userEvent.setup();
    const retry = vi.fn();
    const submit = vi.fn();
    render(
      <form onSubmit={submit}>
        <Failed error={new Unreached("GET /tasks")} tryAgain={retry} />
      </form>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("The service cannot be reached");
    expect(retry).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(retry).toHaveBeenCalledTimes(1);
    expect(submit).not.toHaveBeenCalled();
  });

  it.each([
    ["a local refusal", new LocalRefusal("Select a file"), "Select a file"],
    [
      "its own words for an empty refusal",
      new ApiError("GET /tasks", { ...REFUSED, said: "  " }),
      "Something went wrong",
    ],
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
    expect(failureText(error)).toBe(said);
    render(<Failed error={error} />);

    expect(screen.getByRole("alert")).toHaveTextContent(said);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});
