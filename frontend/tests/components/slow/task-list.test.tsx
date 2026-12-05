import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { TaskList } from "@/components/task-list";
import { PAGE_MAX } from "@/mocks/pages";
import { taskStore } from "@/mocks/store";
import { renderWithQuery } from "../../render.tsx";

describe("TaskList", () => {
  it("adds a task and shows it in the table", async () => {
    const user = userEvent.setup();
    renderWithQuery(<TaskList />);
    await screen.findByText("Read AGENTS.md");

    await user.type(screen.getByLabelText("New task title"), "Ship the template");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(await screen.findByText("Ship the template")).toBeInTheDocument();
  });
});

describe("TaskList pages", () => {
  it("reads the next page when the person asks for more", async () => {
    const user = userEvent.setup();
    for (let n = 1; n <= PAGE_MAX; n++) {
      taskStore.create({ title: `Task ${n}` });
    }
    renderWithQuery(<TaskList />);
    expect(await screen.findByText(`Task ${PAGE_MAX}`)).toBeInTheDocument();
    expect(screen.queryByText("Read AGENTS.md")).not.toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "Load more" }));

    expect(await screen.findByText("Read AGENTS.md")).toBeInTheDocument();
    expect(screen.getByText("Task 1")).toBeInTheDocument();
  });

  it("offers no more after the last page", async () => {
    const user = userEvent.setup();
    for (let n = 1; n <= PAGE_MAX; n++) {
      taskStore.create({ title: `Task ${n}` });
    }
    renderWithQuery(<TaskList />);
    await user.click(await screen.findByRole("button", { name: "Load more" }));

    await screen.findByText("Read AGENTS.md");
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("reads from the first page again when the page it asked for starts after a removed task", async () => {
    const user = userEvent.setup();
    const oldest = taskStore.create({ title: "Task 1" });
    for (let n = 2; n <= PAGE_MAX; n++) {
      taskStore.create({ title: `Task ${n}` });
    }
    renderWithQuery(<TaskList />);
    await screen.findByText(`Task ${PAGE_MAX}`);
    taskStore.remove(oldest.id);

    await user.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("Task not found")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Load more" }));

    expect(await screen.findByText("Replace this demo with a real feature")).toBeInTheDocument();
    expect(screen.queryByText("Task not found")).not.toBeInTheDocument();
  });
});
