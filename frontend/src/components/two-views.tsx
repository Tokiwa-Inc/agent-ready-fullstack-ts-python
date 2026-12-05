import type { VersionedJob, VersionedTask } from "@/api/changes";

export function TwoViews({
  tasks,
  job,
}: {
  tasks: readonly VersionedTask[];
  job: VersionedJob | undefined;
}) {
  return (
    <section>
      <ul>
        {tasks.map((task) => (
          <li key={task.id} data-task={task.id} data-done={String(task.done)}>
            {task.title}
          </li>
        ))}
      </ul>
      {job === undefined ? null : (
        <p
          data-job={job.id}
          data-job-task={job.task ?? ""}
          data-closed={String(job.state === "done")}
        >
          {job.state === "done" ? `Closed task ${job.task ?? ""}` : "Closing…"}
        </p>
      )}
    </section>
  );
}
