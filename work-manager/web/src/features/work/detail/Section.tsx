import { useState } from "react";
import type { ReactNode } from "react";
import { Icon } from "../../../bbb/components/Icon/Icon";

/** A titled group on a page. Collapsible sections render their content only while open. */
export function Section({
  title,
  count,
  hint,
  tone,
  action,
  collapsible = false,
  defaultOpen = true,
  children,
}: {
  title: string;
  count?: number;
  /** Quiet text after the title. */
  hint?: ReactNode;
  tone?: "danger";
  action?: ReactNode;
  collapsible?: boolean;
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="wm-section" aria-label={title} data-tone={tone}>
      <header className="wm-section__header">
        <h2>
          {collapsible ? (
            <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
              <Icon name={open ? "chevron-down" : "chevron-right"} />
              {title}
            </button>
          ) : (
            title
          )}
        </h2>
        {count !== undefined && <span className="wm-section__hint">{count}</span>}
        {hint && <span className="wm-section__hint">{hint}</span>}
        {action && <div className="wm-section__action">{action}</div>}
      </header>
      {(open || !collapsible) && children}
    </section>
  );
}
