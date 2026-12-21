import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import type { WorkManagerApi } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { SearchField } from "../../bbb/components/SearchField/SearchField";
import { Select } from "../../bbb/components/Select/Select";

interface PickerItem {
  id: string;
  title: string;
}

/** Search needs at least this many characters; shorter input shows the title-sorted list. */
const MIN_SEARCH = 2;

/**
 * Chooses one work item. With no search text it lists the first items by title;
 * with search text it asks the server, so items beyond the first page can be found.
 */
export function ItemPicker({
  api,
  workspaceId,
  label,
  value,
  onChange,
  excludeId,
  noneOption,
  placeholder,
  disabled = false,
}: {
  api: WorkManagerApi;
  workspaceId: string;
  label: string;
  value: string | null;
  onChange: (id: string) => void;
  excludeId?: string;
  noneOption?: { id: string; label: string };
  placeholder: string;
  disabled?: boolean;
}) {
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  // Titles seen so far, so the chosen item keeps its name after the search changes.
  const titles = useRef(new Map<string, string>());

  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(text.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [text]);

  const items = useQuery({
    queryKey: queryKeys.itemPicker(workspaceId, search),
    queryFn: async ({ signal }): Promise<PickerItem[]> => {
      if (search.length >= MIN_SEARCH) {
        const page = await api.search(workspaceId, search, undefined, signal);
        return page.items
          .filter((hit) => hit.family === "work_item")
          .map((hit) => ({ id: hit.target.id, title: hit.title }));
      }
      const page = await api.listWork(workspaceId, "all", { limit: 100, sort: "title", direction: "asc" }, signal);
      return page.items.map((item) => ({ id: item.id, title: item.title }));
    },
    staleTime: 15_000,
  });

  const results = (items.data ?? []).filter((entry) => entry.id !== excludeId);
  for (const entry of results) titles.current.set(entry.id, entry.title);

  const options = [
    ...(noneOption ? [noneOption] : []),
    ...results.map((entry) => ({ id: entry.id, label: entry.title })),
  ];
  // Keep the current choice visible even when the current results do not include it.
  if (value && !options.some((option) => option.id === value)) {
    options.unshift({ id: value, label: titles.current.get(value) ?? "Selected item" });
  }

  return (
    <div className="item-picker">
      <SearchField
        label={`Search for ${label.toLowerCase()}`}
        placeholder="Type to search…"
        value={text}
        onChange={setText}
        disabled={disabled}
      />
      {items.isError && (
        <Alert title="Could not load items" tone="danger">
          {errorMessage(items.error)}
        </Alert>
      )}
      <Select
        label={label}
        options={options}
        value={value}
        onChange={onChange}
        placeholder={items.isPending ? "Loading…" : placeholder}
        disabled={disabled || items.isPending}
      />
      {search.length > 0 && search.length < MIN_SEARCH && (
        <p className="muted small">Type at least {MIN_SEARCH} characters to search all items.</p>
      )}
    </div>
  );
}
