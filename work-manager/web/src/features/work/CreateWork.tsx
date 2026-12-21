import { queryKeys } from "../../shared/cache";
import { useQuery } from "@tanstack/react-query";
import { useRef, useState } from "react";
import type { FormEvent } from "react";
import type { WorkItem } from "../../api";
import { errorMessage } from "../../api";
import { Alert } from "../../bbb/components/Alert/Alert";
import { Button } from "../../bbb/components/Button/Button";
import { ModalDialog } from "../../bbb/components/Dialog/Dialog";
import { Icon } from "../../bbb/components/Icon/Icon";
import type { IconName } from "../../bbb/components/Icon/Icon";
import { Textarea } from "../../bbb/components/Textarea/Textarea";
import { TextField } from "../../bbb/components/TextField/TextField";
import { createWork } from "./create-work";
import { relativeDay, timeOfDay } from "../../shared/dates";
import { dispositionLabels, minutesLabel, priorityLabels } from "../../shared/format";
import { parseQuickAdd } from "./quick-add";
import type { QuickToken, TokenKind } from "./quick-add";
import type { NewWorkDefaults } from "./work-context";
import { useWork } from "./work-context";

const tokenIcons: Record<TokenKind, IconName> = {
  date: "calendar",
  priority: "flag",
  project: "folder",
  label: "tag",
  estimate: "clock",
};

/** New work item. Phrases in the title, such as "tomorrow p1 #website", fill in the planning fields. */
export function CreateWork({
  defaults,
  onClose,
  onCreated,
}: {
  defaults: NewWorkDefaults;
  onClose: () => void;
  onCreated: (item: WorkItem, problems: string[]) => void;
}) {
  const { api, workspaceId, projects, projectTitles } = useWork();
  const [text, setText] = useState("");
  const [description, setDescription] = useState("");
  const [intent, setIntent] = useState("");
  const [ignored, setIgnored] = useState<ReadonlySet<string>>(new Set());
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  // Reuse the idempotency key while the content is unchanged, so a retried submit cannot duplicate the item.
  const draft = useRef<{ content: string; key: string } | null>(null);
  const labels = useQuery({
    queryKey: queryKeys.labels(workspaceId, false),
    queryFn: ({ signal }) => api.listLabels(workspaceId, signal),
    staleTime: 60_000,
  });

  const parsed = parseQuickAdd(text, { projects, labels: labels.data ?? [] }, ignored);
  const isProject = defaults.typeKey === "project";
  const noun = isProject ? "project" : "item";

  function tokenLabel(token: QuickToken): string {
    switch (token.kind) {
      case "date":
        return `Due ${relativeDay(parsed.dueAt!)}, ${timeOfDay(parsed.dueAt!)}`;
      case "priority":
        return `${priorityLabels[parsed.priority!]} priority`;
      case "estimate":
        return minutesLabel(parsed.estimate);
      case "project":
        return projectTitles.get(parsed.projectId!) ?? "Project";
      case "label": {
        const index = parsed.tokens.filter((entry) => entry.kind === "label").indexOf(token);
        return labels.data?.find((label) => label.id === parsed.labelIds[index])?.name ?? "Label";
      }
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!parsed.title || busy) return;
    setError("");
    setBusy(true);
    const input = {
      ...defaults,
      title: parsed.title,
      description,
      intent: intent.trim() || undefined,
      parentId: parsed.projectId ?? defaults.parentId,
      dueAt: parsed.dueAt ?? defaults.dueAt,
      priority: parsed.priority,
      estimate: parsed.estimate,
      labelIds: parsed.labelIds,
    };
    const content = JSON.stringify(input);
    if (draft.current?.content !== content) draft.current = { content, key: crypto.randomUUID() };
    try {
      const { item, problems } = await createWork(api, workspaceId, input, draft.current.key);
      onCreated(item, problems);
    } catch (failure) {
      setError(errorMessage(failure));
      setBusy(false);
    }
  }

  const place =
    (defaults.parentId && projectTitles.get(defaults.parentId)) || dispositionLabels[defaults.disposition ?? "inbox"];

  return (
    <ModalDialog
      title={isProject ? "New project" : "New work item"}
      trigger={<span hidden />}
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose();
      }}
    >
      <form className="stack" onSubmit={submit}>
        {error && (
          <Alert title={`Could not create the ${noun}`} tone="danger">
            {error}
          </Alert>
        )}
        <TextField
          label="Title"
          hint="Try “Send the invoice tomorrow 3pm p1 #website @customer ~30m”."
          name="title"
          placeholder="What needs doing?"
          value={text}
          onChange={(event) => setText(event.target.value)}
          disabled={busy}
          required
          autoFocus
          autoComplete="off"
        />
        {parsed.tokens.length > 0 && (
          <ul className="chip-list" aria-label="Read from the title">
            {parsed.tokens.map((token) => (
              <li key={`${token.kind}:${token.start}`} className="chip">
                <Icon name={tokenIcons[token.kind]} />
                {tokenLabel(token)}
                <button
                  type="button"
                  className="chip-remove"
                  aria-label={`Keep “${token.text}” as part of the title`}
                  onClick={() => setIgnored(new Set([...ignored, token.text.toLowerCase()]))}
                >
                  <Icon name="x" />
                </button>
              </li>
            ))}
          </ul>
        )}
        <Textarea
          label="Description"
          hint="Optional."
          name="description"
          rows={3}
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          disabled={busy}
        />
        <Textarea
          label="Intent"
          hint="Optional. Why this work matters."
          name="intent"
          rows={2}
          value={intent}
          onChange={(event) => setIntent(event.target.value)}
          disabled={busy}
        />
        <div className="row-between">
          <p className="muted small">Goes to {parsed.projectId ? projectTitles.get(parsed.projectId) : place}.</p>
          <div className="button-row">
            <Button variant="ghost" onPress={onClose} disabled={busy}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" disabled={busy || !parsed.title}>
              {busy ? "Creating…" : `Create ${noun}`}
            </Button>
          </div>
        </div>
      </form>
    </ModalDialog>
  );
}
