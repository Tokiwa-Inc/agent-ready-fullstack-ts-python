import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { TaskList } from "@/components/task-list";
import { server } from "@/mocks/node";
import { heldUntilTheTestEnds } from "../held.ts";
import { renderWithQuery } from "../render.tsx";

describe("TaskList", () => {
  it("renders the tasks the API returns", async () => {
    renderWithQuery(<TaskList />);

    expect(await screen.findByText("Read AGENTS.md")).toBeInTheDocument();
    expect(screen.getByText("Run the app in mock mode")).toBeInTheDocument();
    expect(screen.queryByText("Loading…")).not.toBeInTheDocument();
  });

  it("says which half is answering", async () => {
    renderWithQuery(<TaskList />);

    expect(await screen.findByText(/Mock mode/)).toBeInTheDocument();
    expect(screen.queryByText(/Live mode/)).not.toBeInTheDocument();
  });

  it("removes a task", async () => {
    const user = userEvent.setup();
    renderWithQuery(<TaskList />);
    await screen.findByText("Read AGENTS.md");

    await user.click(screen.getByRole("button", { name: 'Delete "Read AGENTS.md"' }));

    await waitFor(() => {
      expect(screen.queryByText("Read AGENTS.md")).not.toBeInTheDocument();
    });
  });

  it("marks a task done", async () => {
    const user = userEvent.setup();
    renderWithQuery(<TaskList />);
    const row = (await screen.findByText("Run the app in mock mode")).closest("tr");
    expect(row).not.toBeNull();

    await user.click(within(row as HTMLElement).getByRole("checkbox"));

    await waitFor(() => {
      expect(within(row as HTMLElement).getByRole("checkbox")).toBeChecked();
    });
  });

  it("shows loading and cancels its unanswered request on unmount", async () => {
    let received: Request | undefined;
    server.use(
      http.get("/api/tasks", ({ request }) => {
        received = request;
        return heldUntilTheTestEnds();
      }),
    );
    const view = renderWithQuery(<TaskList />);

    expect(await screen.findByText("Loading…")).toBeInTheDocument();
    await waitFor(() => expect(received).toBeDefined());
    view.unmount();
    expect(received?.signal.aborted).toBe(true);
  });
});

describe("TaskList failures", () => {
  it("draws a failed read that the server explained in no words, and reads again on Try again", async () => {
    const user = userEvent.setup();
    server.use(
      http.get("/api/tasks", () => new HttpResponse(null, { status: 500 }), { once: true }),
    );
    renderWithQuery(<TaskList />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong");
    expect(screen.queryByText(/failed with 500/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByText("Read AGENTS.md")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("draws a refused read in the words the server declared", async () => {
    server.use(
      http.get("/api/tasks", () =>
        HttpResponse.json({ detail: "This list is closed" }, { status: 409 }),
      ),
    );
    renderWithQuery(<TaskList />);

    expect(await screen.findByRole("alert")).toHaveTextContent("This list is closed");
  });

  it("reads again after the wait the server asked for, and draws no failure", async () => {
    let reached = 0;
    server.use(
      http.get(
        "/api/tasks",
        () => {
          reached += 1;
          return HttpResponse.json(
            { detail: "The service is busy" },
            { status: 503, headers: { "retry-after": "0" } },
          );
        },
        { once: true },
      ),
    );
    renderWithQuery(<TaskList />);

    expect(await screen.findByText("Read AGENTS.md")).toBeInTheDocument();
    expect(reached).toBe(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("TaskList failed writes", () => {
  it("draws a failed write in the words the server declared, with no Try again", async () => {
    const user = userEvent.setup();
    server.use(
      http.post("/api/tasks", () =>
        HttpResponse.json(
          { detail: "The input holds a value that cannot be stored" },
          { status: 422 },
        ),
      ),
    );
    renderWithQuery(<TaskList />);
    await screen.findByText("Read AGENTS.md");

    await user.type(screen.getByRole("textbox", { name: "New task title" }), "Ship it");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The input holds a value that cannot be stored",
    );
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });

  it("stops drawing a failed write once a later write succeeds", async () => {
    const user = userEvent.setup();
    server.use(
      http.post("/api/tasks", () =>
        HttpResponse.json({ detail: "This list is closed" }, { status: 409 }),
      ),
    );
    renderWithQuery(<TaskList />);
    const row = (await screen.findByText("Run the app in mock mode")).closest("tr");
    await user.type(screen.getByRole("textbox", { name: "New task title" }), "Ship it");
    await user.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This list is closed");

    await user.click(within(row as HTMLElement).getByRole("checkbox"));

    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });
});

describe("TaskList pages", () => {
  it("offers no more when every task is on the first page", async () => {
    renderWithQuery(<TaskList />);

    expect(await screen.findByText("Read AGENTS.md")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });
});
