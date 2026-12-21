import { queryKeys } from "../shared/cache";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { ReactElement } from "react";
import { CommandPalette } from "../bbb/components/CommandPalette/CommandPalette";
import type { CommandItem } from "../bbb/components/CommandPalette/CommandPalette";
import { Icon } from "../bbb/components/Icon/Icon";
import { visibleGroups, viewDescription, viewIcons, viewLabel } from "./views";
import type { ViewId } from "./views";
import { useWork } from "../features/work/work-context";

const MIN_SEARCH = 2;

/** Jump to any page or project, start an action, or find work by its text. */
export function WorkPalette({
  trigger,
  open,
  onOpenChange,
  capabilities,
  onView,
  onSearch,
}: {
  trigger: ReactElement;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  capabilities: ReadonlySet<string> | undefined;
  onView: (view: ViewId) => void;
  onSearch: (term: string) => void;
}) {
  const { api, workspaceId, projects, open: openItem, openProject, create, canWrite } = useWork();
  const [query, setQuery] = useState("");
  const [term, setTerm] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setTerm(query.trim()), 200);
    return () => window.clearTimeout(timer);
  }, [query]);
  const hits = useQuery({
    queryKey: queryKeys.search(workspaceId, "palette", term),
    queryFn: ({ signal }) => api.search(workspaceId, term, undefined, signal),
    enabled: open && term.length >= MIN_SEARCH,
    staleTime: 10_000,
  });

  const typed = query.trim();
  // The palette filters items by their text; the server already matched these, so the query is a keyword.
  const found: CommandItem[] =
    typed.length >= MIN_SEARCH
      ? [
          ...(term === typed ? hits.data?.items ?? [] : [])
            .filter((hit) => hit.family === "work_item")
            .slice(0, 8)
            .map((hit) => ({
              id: `item:${hit.target.id}`,
              label: hit.title,
              group: "Work",
              keywords: [typed],
              leading: <Icon name="square-check" />,
            })),
          {
            id: "search",
            label: `Search everything for “${typed}”`,
            group: "Work",
            keywords: [typed],
            leading: <Icon name="search" />,
          },
        ]
      : [];
  const items: CommandItem[] = [
    ...found,
    ...(canWrite
      ? [
          { id: "new", label: "New work item", group: "Actions", shortcut: ["Q"], leading: <Icon name="plus" /> },
          { id: "new-project", label: "New project", group: "Actions", leading: <Icon name="folder-plus" /> },
        ]
      : []),
    ...visibleGroups(capabilities).flatMap((group) =>
      group.views.map((view) => ({
        id: `view:${view}`,
        label: viewLabel(view),
        description: viewDescription(view),
        group: "Go to",
        keywords: group.label ? [group.label] : [],
        leading: <Icon name={viewIcons[view]} />,
      })),
    ),
    ...projects.map(({ id, name }) => ({
      id: `project:${id}`,
      label: name,
      group: "Projects",
      leading: <Icon name="folder" />,
    })),
  ];

  function run(id: string) {
    const [kind, value = ""] = id.split(/:(.*)/s);
    if (kind === "item") openItem(value);
    else if (kind === "view") onView(value as ViewId);
    else if (kind === "project") openProject(value);
    else if (kind === "new") create();
    else if (kind === "new-project") create({ typeKey: "project" });
    else onSearch(typed);
  }

  return (
    <CommandPalette
      trigger={trigger}
      title="Search and commands"
      searchLabel="Search work and commands"
      placeholder="Search work, or jump to a page…"
      open={open}
      onOpenChange={(next) => {
        onOpenChange(next);
        if (!next) setQuery("");
      }}
      query={query}
      onQueryChange={setQuery}
      items={items}
      onAction={run}
    />
  );
}
