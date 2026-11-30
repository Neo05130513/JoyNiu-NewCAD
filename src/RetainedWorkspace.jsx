import { Suspense, useEffect, useState } from 'react'
import ErrorBoundary from './ErrorBoundary.jsx'

// Switching tools must not throw away an unfinished drawing, assembly or
// parameter form. The parent keys this boundary by authenticated account.
export default function RetainedWorkspace({ active, label = '工作区', children }) {
  const [visited, setVisited] = useState(active)
  useEffect(() => { if (active) setVisited(true) }, [active])
  if (!visited && !active) return null
  return (
    <div className="retained-workspace" hidden={!active}>
      <ErrorBoundary name={label}>
        <Suspense fallback={<div className="workspace-loading" role="status">正在加载{label}…</div>}>
          {children}
        </Suspense>
      </ErrorBoundary>
    </div>
  )
}
