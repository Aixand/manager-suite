import { useRef, useState } from "react";
import type { FormEvent } from "react";
import { errorMessage } from "../../api";
import { Button } from "../../bbb/components/Button/Button";
import { Icon } from "../../bbb/components/Icon/Icon";
import { createWork } from "./create-work";
import { notify } from "../../shared/toast";
import type { NewWorkDefaults } from "./work-context";
import { useWork } from "./work-context";

/** "Add item" at the end of a list. It stays open, so several items can be added in a row. */
export function InlineAdd({ defaults, label = "Add item" }: { defaults: NewWorkDefaults; label?: string }) {
  const { api, workspaceId, changed, canWrite } = useWork();
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  // A retry of the same title reuses its key, so it cannot create a second item.
  const draft = useRef<{ title: string; key: string } | null>(null);
  const input = useRef<HTMLInputElement>(null);

  if (!canWrite) return null;
  if (!open)
    return (
      <button type="button" className="inline-add" onClick={() => setOpen(true)}>
        <Icon name="plus" />
        {label}
      </button>
    );

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const clean = title.trim();
    if (!clean || busy) return;
    setBusy(true);
    if (draft.current?.title !== clean) draft.current = { title: clean, key: crypto.randomUUID() };
    try {
      const { item, problems } = await createWork(api, workspaceId, { title: clean, ...defaults }, draft.current.key);
      draft.current = null;
      setTitle("");
      changed(item);
      if (problems.length > 0) notify(`${item.title} was added, with problems`, problems.join(" "));
    } catch (failure) {
      notify("Could not add the item", errorMessage(failure));
    } finally {
      setBusy(false);
      input.current?.focus();
    }
  }

  return (
    <form
      className="inline-add inline-add--open"
      onSubmit={submit}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation();
        setOpen(false);
        setTitle("");
      }}
    >
      <Icon name="plus" />
      <input
        ref={input}
        autoFocus
        aria-label={label}
        placeholder="What needs doing?"
        value={title}
        readOnly={busy}
        onChange={(event) => setTitle(event.target.value)}
      />
      <Button size="sm" variant="ghost" onPress={() => setOpen(false)}>
        Done
      </Button>
      <Button size="sm" variant="secondary" type="submit" disabled={busy || !title.trim()}>
        Add
      </Button>
    </form>
  );
}
