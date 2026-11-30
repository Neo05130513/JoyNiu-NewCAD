import { Component } from 'react'

export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null, resetKey: props.resetKey }
  }

  static getDerivedStateFromError(error) {
    return { error: error || new Error('页面渲染异常') }
  }

  static getDerivedStateFromProps(props, state) {
    if (props.resetKey !== state.resetKey) {
      return { error: null, resetKey: props.resetKey }
    }
    return null
  }

  componentDidCatch(error, info) {
    this.props.onError?.(error, info)
  }

  reset = () => {
    this.setState({ error: null })
  }

  reload = () => {
    globalThis.window?.location?.reload?.()
  }

  render() {
    if (!this.state.error) return this.props.children
    const title = this.props.name ? `${this.props.name}遇到异常` : '页面渲染遇到异常'
    return (
      <section className="workspace-error-boundary" role="alert">
        <h2>{title}</h2>
        <p>当前工作区的本地草稿与已保存项目未受影响。可以点击重试恢复视图，或刷新页面后继续。</p>
        <div className="workspace-error-actions">
          <button type="button" className="primary-button" onClick={this.reset}>重试</button>
          <button type="button" className="secondary-button" onClick={this.reload}>刷新页面</button>
        </div>
      </section>
    )
  }
}
