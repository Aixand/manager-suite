import type { CSSProperties, ReactNode } from 'react'
import { Checkbox } from '../Checkbox/Checkbox'
import { Icon } from '../Icon/Icon'
import type { IconName } from '../Icon/iconData'
import './TaskRow.css'

/**
 * A task in a list, as a card: a (priority-colored) completion checkbox, the title,
 * an optional notes preview, a line of metadata (TaskRowMeta), trailing content such as
 * assignees or the project, and actions revealed on hover or focus.
 */
export type TaskRowProps = {
  title: string
  /** Shows the completion checkbox when provided. */
  completed?: boolean
  onCompletedChange?: (completed: boolean) => void
  /** Makes the title a button that opens the task. */
  onOpen?: () => void
  /** One-line preview of the task's notes. */
  description?: ReactNode
  /** Metadata under the title. Compose TaskRowMeta items (date, subtasks, comments, labels). */
  meta?: ReactNode
  /** Right-aligned content, such as a priority flag or a date chip. */
  trailing?: ReactNode
  selected?: boolean
  disabled?: boolean
  /** Checkbox ring/fill color, e.g. `var(--bbb-color-priority-1)` for an urgent task. */
  color?: string
  /** Quick actions (edit, schedule, more) shown on hover and keyboard focus. */
  actions?: ReactNode
  /** A rank shown before the checkbox, e.g. 1–3 for today's focus. */
  rank?: number
  className?: string
}

export function TaskRow({
  title,
  completed = false,
  onCompletedChange,
  onOpen,
  meta,
  trailing,
  selected = false,
  disabled = false,
  color,
  description,
  actions,
  rank,
  className = '',
}: TaskRowProps) {
  return (
    <div
      className={`bbb-task-row ${className}`.trim()}
      data-completed={completed || undefined}
      data-selected={selected || undefined}
    >
      {rank !== undefined && <span className="bbb-task-row__rank" aria-hidden="true">{rank}</span>}
      {onCompletedChange && (
        <Checkbox
          className="bbb-task-row__check"
          label={`Complete ${title}`}
          hideLabel
          isSelected={completed}
          onChange={onCompletedChange}
          disabled={disabled}
          color={color}
        />
      )}
      <div className="bbb-task-row__body">
        <span className="bbb-task-row__title">
          {onOpen ? (
            <button type="button" className="bbb-task-row__open" onClick={onOpen} disabled={disabled}>
              {title}
            </button>
          ) : (
            title
          )}
        </span>
        {description && <span className="bbb-task-row__description">{description}</span>}
        {meta && <span className="bbb-task-row__meta">{meta}</span>}
      </div>
      {trailing && <span className="bbb-task-row__trailing">{trailing}</span>}
      {actions && <span className="bbb-task-row__actions">{actions}</span>}
    </div>
  )
}

export type TaskRowMetaProps = {
  icon?: IconName
  /** Status tone for dates and deadlines; `custom` uses `color` (labels, projects). */
  tone?: 'neutral' | 'danger' | 'success' | 'warning' | 'accent' | 'support'
  /** Any CSS color, for user data such as a label or project color. */
  color?: string
  /** A small dot before the text (e.g. project color). */
  dot?: boolean
  children: ReactNode
}

/** One item in a task row's metadata line: icon + text, optionally colored. */
export function TaskRowMeta({ icon, tone = 'neutral', color, dot, children }: TaskRowMetaProps) {
  return (
    <span className="bbb-task-row-meta" data-tone={color ? undefined : tone}
      style={color ? ({ '--bbb-task-meta-color': color } as CSSProperties) : undefined}>
      {dot && <span className="bbb-task-row-meta__dot" aria-hidden="true" />}
      {icon && <Icon name={icon} />}
      {children}
    </span>
  )
}
