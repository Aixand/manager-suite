import createClient from "openapi-fetch";
import type { paths } from "../generated/api";
import { limitedFetch } from "./limited-fetch";
import type { WorkItem } from "./types";

interface Page<T> {
  items: T[];
  offset: number;
  has_more: boolean;
}

export async function collectPages<T>(
  load: (offset: number) => Promise<Page<T>>,
): Promise<T[]> {
  const items: T[] = [];
  let offset = 0;
  for (;;) {
    const page = await load(offset);
    items.push(...page.items);
    if (!page.has_more || page.items.length === 0) return items;
    offset = page.offset + page.items.length;
  }
}

export function createApiClient(credential: string, onUnauthorized?: () => void) {
  const client = createClient<paths>({
    headers: { Authorization: `Bearer ${credential}` },
    cache: "no-store",
    fetch: limitedFetch,
  });
  if (onUnauthorized) {
    client.use({
      onResponse({ response }) {
        if (response.status === 401) onUnauthorized();
      },
    });
  }

  return client;
}

export type ApiClient = ReturnType<typeof createApiClient>;

export function itemParams(item: Pick<WorkItem, "workspace_id" | "id" | "version">) {
  return {
    path: { workspace_id: item.workspace_id, work_item_id: item.id },
    header: { "If-Match": `"${item.version}"` },
  };
}
