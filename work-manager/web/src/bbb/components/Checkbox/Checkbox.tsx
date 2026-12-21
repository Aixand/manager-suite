import { Checkbox as AriaCheckbox, Text } from 'react-aria-components'
import type { CheckboxProps as AriaCheckboxProps } from 'react-aria-components'
import type { CSSProperties } from 'react'
import { Icon } from '../Icon/Icon'
import '../FormField/ChoiceControl.css'
import './Checkbox.css'

export type CheckboxProps = Omit<AriaCheckboxProps, 'children' | 'className' | 'isDisabled'> & {
  label: string
  hideLabel?: boolean
  description?: string
  disabled?: boolean
  /**
   * Any CSS color (or token, e.g. `var(--bbb-color-priority-1)`) for the box ring and fill.
   * Use for user data such as task priority; leave unset for ordinary form choices.
   */
  color?: string
  className?: string
}

export function Checkbox({
  label,
  hideLabel = false,
  description,
  disabled,
  color,
  className = '',
  ...props
}: CheckboxProps) {
  return (
    <AriaCheckbox
      {...props}
      aria-label={props['aria-label'] ?? label}
      isDisabled={disabled}
      data-colored={color ? true : undefined}
      style={color ? ({ '--bbb-checkbox-color': color } as CSSProperties) : undefined}
      className={`bbb-choice bbb-checkbox ${className}`}
    >
      {({ isIndeterminate }) => (
        <>
          <span className="bbb-choice__indicator bbb-checkbox__box" aria-hidden="true">
            <Icon name={isIndeterminate ? 'minus' : 'check'} />
          </span>
          <span className={hideLabel ? 'bbb-visually-hidden' : 'bbb-checkbox__copy'}>
            <span>{label}</span>
            {description && (
              <Text slot="description" className="bbb-checkbox__description">
                {description}
              </Text>
            )}
          </span>
        </>
      )}
    </AriaCheckbox>
  )
}
