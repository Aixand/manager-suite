import { Radio, RadioGroup } from 'react-aria-components'
import { useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import './SegmentedControl.css'

export type SegmentedControlProps = {
  label: string
  value?: string
  defaultValue?: string
  onChange?: (value: string) => void
  disabled?: boolean
  /** `sm` (32px) for toolbars and dense UI; `md` (40px) beside buttons and fields. */
  size?: 'sm' | 'md'
  /** Stretch options to fill the container (e.g. on narrow screens). Content width by default. */
  fullWidth?: boolean
  className?: string
  options: { value: string; label: string; icon?: ReactNode; disabled?: boolean }[]
}

/**
 * Choose one value or view of the same content: 2–5 short options
 * (List · Board, Day · Week, Comfortable · Compact). For separate content
 * sections use Tabs; for more than five options use Select.
 */
export function SegmentedControl({
  label,
  value,
  defaultValue,
  onChange,
  disabled,
  size = 'sm',
  fullWidth = false,
  className = '',
  options,
}: SegmentedControlProps) {
  // One thumb for the whole group, measured against the selected option so it can slide.
  const groupRef = useRef<HTMLDivElement>(null)
  const [selected, setSelected] = useState(value ?? defaultValue)
  const [thumb, setThumb] = useState<{ x: number; width: number; ready: boolean } | null>(null)
  const current = value !== undefined ? value : selected

  useLayoutEffect(() => {
    const group = groupRef.current
    if (!group) return
    const measure = () => {
      const option = group.querySelector<HTMLElement>('.bbb-segmented__option[data-selected]')
      if (!option) return setThumb(null)
      setThumb((prev) => ({ x: option.offsetLeft, width: option.offsetWidth, ready: prev !== null }))
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(group)
    return () => observer.disconnect()
  }, [current, options.length])

  return (
    <RadioGroup
      ref={groupRef}
      aria-label={label}
      orientation="horizontal"
      isDisabled={disabled}
      value={value}
      defaultValue={defaultValue}
      onChange={(next) => {
        setSelected(next)
        onChange?.(next)
      }}
      data-size={size}
      data-full-width={fullWidth || undefined}
      className={`bbb-segmented ${className}`}
    >
      {thumb && (
        <span
          className="bbb-segmented__thumb"
          aria-hidden="true"
          data-ready={thumb.ready || undefined}
          style={{ '--bbb-segmented-x': `${thumb.x}px`, '--bbb-segmented-w': `${thumb.width}px` } as CSSProperties}
        />
      )}
      {options.map((option) => (
        <Radio
          key={option.value}
          value={option.value}
          isDisabled={option.disabled}
          className="bbb-segmented__option"
        >
          {option.icon && <span className="bbb-segmented__icon" aria-hidden="true">{option.icon}</span>}
          <span className="bbb-segmented__label">{option.label}</span>
        </Radio>
      ))}
    </RadioGroup>
  )
}
