import type { HTMLAttributes, ReactNode } from 'react'
import { Icon } from '../Icon/Icon'
import { Button } from '../Button/Button'
import { useMessages } from '../LocaleProvider/locale'
import type { IconName } from '../Icon/Icon'
import './Alert.css'

export type AlertTone = 'info' | 'success' | 'warning' | 'danger'
const toneIcons: Record<AlertTone, IconName> = {
  info: 'info',
  success: 'check',
  warning: 'triangle-alert',
  danger: 'triangle-alert',
}
export type AlertProps = Omit<HTMLAttributes<HTMLDivElement>, 'title'> & {
  title: string
  tone?: AlertTone
  children?: ReactNode
  /** Inline actions under the message (e.g. Retry). */
  actions?: ReactNode
  /** Shows a dismiss button. The parent removes the alert. */
  onDismiss?: () => void
  dismissLabel?: string
}

export function Alert({
  title,
  tone = 'info',
  children,
  actions,
  onDismiss,
  dismissLabel,
  className = '',
  role = tone === 'danger' ? 'alert' : 'status',
  ...props
}: AlertProps) {
  const { t } = useMessages()
  return (
    <div {...props} role={role} className={`bbb-alert bbb-alert--${tone} ${className}`}>
      <Icon name={toneIcons[tone]} />
      <div className="bbb-alert__body">
        <p className="bbb-alert__title">{title}</p>
        {children && <div className="bbb-alert__description">{children}</div>}
        {actions && <div className="bbb-alert__actions">{actions}</div>}
      </div>
      {onDismiss && (
        <Button variant="ghost" size="sm" iconOnly className="bbb-alert__dismiss"
          aria-label={dismissLabel ?? t('dismissAlert')} onPress={onDismiss}>
          <Icon name="x" />
        </Button>
      )}
    </div>
  )
}
