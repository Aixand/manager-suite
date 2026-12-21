import type { Priority, WorkItem, WorkManagerApi } from "../../api";
import { errorMessage } from "../../api";
import type { NewWorkDefaults } from "./work-context";

export interface NewWork extends NewWorkDefaults {
  title: string;
  description?: string;
  intent?: string;
  priority?: Priority;
  estimate?: number;
  labelIds?: string[];
}

/**
 * Creates an item, then applies the fields that have their own endpoints. The item is kept
 * when a later step fails; `problems` says what is missing so nothing fails silently.
 */
export async function createWork(
  api: WorkManagerApi,
  workspaceId: string,
  input: NewWork,
  key: string,
): Promise<{ item: WorkItem; problems: string[] }> {
  const content = { title: input.title, description: input.description ?? "", intent: input.intent || undefined };
  const typeId = input.typeKey
    ? (await api.listWorkTypes(workspaceId)).find((type) => type.key === input.typeKey)?.id
    : undefined;
  let item = input.parentId
    ? await api.createChild({ workspace_id: workspaceId, id: input.parentId }, content, key)
    : await api.createWork(workspaceId, { ...content, type_id: typeId }, key);

  const problems: string[] = [];
  async function step(name: string, run: () => Promise<WorkItem | void>) {
    try {
      item = (await run()) ?? item;
    } catch (failure) {
      problems.push(`${name}: ${errorMessage(failure)}`);
    }
  }
  const { disposition, labelIds = [] } = input;
  if (disposition && disposition !== item.disposition) await step("Queue", () => api.setDisposition(item, disposition));
  if (input.dueAt || input.priority || input.estimate)
    await step("Planning", () =>
      api.updatePlanning(item, {
        ...(input.dueAt ? { due_at: input.dueAt } : {}),
        ...(input.priority ? { priority: input.priority } : {}),
        ...(input.estimate ? { estimated_minutes: input.estimate } : {}),
      }),
    );
  for (const labelId of labelIds)
    await step("Label", async () => {
      await api.attachLabel(workspaceId, labelId, { kind: "work_item", id: item.id });
    });
  return { item, problems };
}
