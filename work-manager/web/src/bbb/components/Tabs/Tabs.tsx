import {
  SelectionIndicator,
  Tab,
  TabList,
  TabPanel,
  TabPanels,
  Tabs as AriaTabs,
} from 'react-aria-components'
import type { TabsProps as AriaTabsProps } from 'react-aria-components'
import type { ReactNode } from 'react'
import './Tabs.css'

export type TabsProps = Omit<AriaTabsProps, 'children' | 'className'> & {
  label: string
  items: { id: string; label: string; content: ReactNode; disabled?: boolean; count?: number | string }[]
  /**
   * `underline` (default): text tabs on a hairline with a sliding accent bar.
   * `pills`: a recessed track for tabs nested inside cards or panels.
   */
  variant?: 'underline' | 'pills'
  className?: string
}

/**
 * Move between separate sections of content (Overview · Activity · Settings).
 * To change a setting or a view of the same content, use SegmentedControl.
 */
export function Tabs({ label, items, variant = 'underline', className = '', ...props }: TabsProps) {
  return (
    <AriaTabs {...props} data-variant={variant} className={`bbb-tabs ${className}`}>
      <TabList aria-label={label} className="bbb-tabs__list">
        {items.map(item => (
          <Tab key={item.id} id={item.id} isDisabled={item.disabled} className="bbb-tabs__tab">
            <SelectionIndicator className="bbb-tabs__indicator" />
            <span className="bbb-tabs__label">{item.label}</span>
            {item.count !== undefined && <span className="bbb-tabs__count">{item.count}</span>}
          </Tab>
        ))}
      </TabList>
      <TabPanels className="bbb-tabs__panels">
        {items.map(item => (
          <TabPanel key={item.id} id={item.id} className="bbb-tabs__panel">
            {item.content}
          </TabPanel>
        ))}
      </TabPanels>
    </AriaTabs>
  )
}
