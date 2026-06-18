import * as React from 'react'
import { cn } from '../../lib/utils'
interface TooltipProps {
  content: React.ReactNode
  children: React.ReactNode
  className?: string
  wrapperClassName?: string
}
export function Tooltip({ content, children, className, wrapperClassName }: TooltipProps) {
  const [show, setShow] = React.useState(false)
  return (
    <div
      className={cn('relative inline-flex', wrapperClassName)}
      onMouseEnter={() => setShow(true)}
      onMouseLeave={() => setShow(false)}
    >
      {children}
      {show && (
        <div className={cn('absolute bottom-full left-1/2 -translate-x-1/2 mb-1 px-2 py-1 rounded text-xs bg-popover text-popover-foreground border border-border shadow-md whitespace-nowrap z-50', className)}>
          {content}
        </div>
      )}
    </div>
  )
}
