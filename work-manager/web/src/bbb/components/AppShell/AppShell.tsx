import { useCallback, useId, useRef, useState } from 'react'
import type { ReactNode, RefObject } from 'react'
import { Button } from '../Button/Button'
import { Icon } from '../Icon/Icon'
import { Sheet } from '../Sheet/Sheet'
import { SidebarToggle } from '../SidebarNavigation/SidebarToggle'
import { useSidebarToggle } from '../SidebarNavigation/useSidebarToggle'
import './AppShell.css'

export type AppShellSidebarProps = {
  /** True when the desktop sidebar is collapsed to an icon rail. */
  compact: boolean
  /** Call after choosing a destination: closes mobile navigation and focuses the content. */
  onNavigate: () => void
}

export type AppShellProps = {
  /** Accessible name for the whole application frame. */
  label: string
  /** Accessible name for the main content region. */
  contentLabel: string
  /** Title of the navigation sheet on narrow screens. */
  navigationLabel: string
  /** Label for the button that opens navigation on narrow screens. */
  openNavigationLabel: string
  /** Sidebar content, usually SidebarNavigation. Rendered on the chrome, or in a sheet when narrow. */
  sidebar: (props: AppShellSidebarProps) => ReactNode
  /** Shown beside the collapse toggle at the top of the sidebar (brand, workspace switcher). Hidden in rail mode. */
  sidebarHeader?: ReactNode
  /** Pinned to the bottom of the sidebar (account, settings, streak…). Hidden in rail mode. */
  sidebarFooter?: ReactNode
  /** Toolbar content at the top of the canvas (after the navigation button on narrow screens). */
  toolbar?: ReactNode
  /** Optional detail panel beside the canvas (task details, properties). Rendered while provided. */
  inspector?: ReactNode
  /** Accessible name for the inspector region. */
  inspectorLabel?: string
  /** Max width of the canvas content. */
  contentWidth?: 'readable' | 'wide' | 'full'
  /** Start collapsed to the icon rail on wide screens. */
  defaultCollapsed?: boolean
  contentRef?: RefObject<HTMLDivElement | null>
  className?: string
  children: ReactNode
}

/**
 * Application frame: a sidebar on the chrome, an inset rounded canvas for content,
 * and an optional inspector panel. Narrow containers move navigation into a sheet
 * and stack the inspector over the canvas.
 */
export function AppShell({ label, contentLabel, navigationLabel, openNavigationLabel, sidebar, sidebarHeader, sidebarFooter,
  toolbar, inspector, inspectorLabel = 'Details', contentWidth = 'readable', defaultCollapsed = false,
  contentRef, className = '', children }: AppShellProps) {
  const sidebarId = useId()
  const { collapsed, buttonRef, toggle } = useSidebarToggle(defaultCollapsed)
  const [open, setOpen] = useState(false)
  const internalRef = useRef<HTMLDivElement>(null)
  const canvasRef = contentRef ?? internalRef
  const triggerRef = useRef<HTMLButtonElement>(null)
  const onNavigate = useCallback(() => {
    setOpen(false)
    requestAnimationFrame(() => canvasRef.current?.focus({ preventScroll: true }))
  }, [canvasRef])

  const compact = !open && collapsed
  const nav = sidebar({ compact, onNavigate })

  return (
    <div className={`bbb-app-shell-frame ${className}`} role="group" aria-label={label}>
      <div className="bbb-app-shell" data-collapsed={collapsed || undefined} data-inspector={inspector ? true : undefined}>
        <aside id={sidebarId} className="bbb-app-shell__sidebar bbb-sidebar-region" aria-label={navigationLabel}>
          <div className="bbb-app-shell__sidebar-header">
            {sidebarHeader && !compact && <div className="bbb-app-shell__sidebar-header-content">{sidebarHeader}</div>}
            <SidebarToggle collapsed={collapsed} controls={sidebarId} buttonRef={buttonRef} onToggle={toggle} />
          </div>
          {!open && (
            <>
              <div className="bbb-app-shell__nav">{nav}</div>
              {sidebarFooter && !compact && <div className="bbb-app-shell__sidebar-footer">{sidebarFooter}</div>}
            </>
          )}
        </aside>

        <div ref={canvasRef} className="bbb-app-shell__canvas" role="region" aria-label={contentLabel} tabIndex={-1}>
          <div className="bbb-app-shell__toolbar">
            <span className="bbb-app-shell__mobile-toggle">
              <Sheet title={navigationLabel} side="start" open={open} onOpenChange={setOpen}
                trigger={<Button ref={triggerRef} variant="ghost" iconOnly aria-label={openNavigationLabel}><Icon name="panel-left" /></Button>}>
                <div className="bbb-app-shell__drawer">
                  {sidebarHeader}
                  {nav}
                  {sidebarFooter}
                </div>
              </Sheet>
            </span>
            {toolbar && <div className="bbb-app-shell__toolbar-content">{toolbar}</div>}
          </div>
          <div className="bbb-app-shell__content" data-width={contentWidth}>{children}</div>
        </div>

        {inspector && (
          <aside className="bbb-app-shell__inspector" aria-label={inspectorLabel}>
            {inspector}
          </aside>
        )}
      </div>
    </div>
  )
}
