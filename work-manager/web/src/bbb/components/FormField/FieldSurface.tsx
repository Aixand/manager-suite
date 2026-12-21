import type { ReactNode, Ref } from 'react'

export type FieldVariant = 'filled' | 'outlined' | 'subtle' | 'plain'
export type FieldSurfaceProps = {
  children: ReactNode
  label?: ReactNode
  variant?: FieldVariant
  invalid?: boolean
  ref?: Ref<HTMLDivElement>
}

/**
 * Field styles (see Foundations → Fields for when to use each):
 *  outlined (default) · filled (floating label) · subtle · plain.
 * Filled places the label inside the surface; the others place it above.
 */
export function FieldSurface({ children, label, variant = 'outlined', invalid, ref }: FieldSurfaceProps) {
  return (
    <>
      {variant !== 'filled' && label}
      <div
        className="bbb-field__surface"
        data-variant={variant}
        ref={ref}
        data-invalid={invalid || undefined}
        onClick={event => {
          if (
            event.target instanceof Element &&
            event.target.closest('input, textarea, select, button, a, label, [contenteditable]')
          )
            return
          const control = event.currentTarget.querySelector<HTMLElement>(
            'input:not([type="hidden"]):not(:disabled), textarea:not(:disabled), select:not(:disabled), [role="spinbutton"][contenteditable="true"]:not([aria-disabled="true"])',
          )
          control?.focus()
        }}
      >
        {variant === 'filled' && label}
        {children}
      </div>
    </>
  )
}
