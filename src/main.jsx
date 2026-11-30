import React from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import ErrorBoundary from './ErrorBoundary.jsx'
import './styles.css'
import './currentcad-theme.css'
import './usability.css'
import './workbench-layout.css'
import './customer.css'
import './studio-shell.css'

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <ErrorBoundary name="JoyNiu CAD 工作台">
      <App />
    </ErrorBoundary>
  </React.StrictMode>,
)
