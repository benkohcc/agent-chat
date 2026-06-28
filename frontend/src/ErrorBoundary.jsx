import React from "react";

/*
 * Wraps a subtree so a render error in one block (e.g. a malformed persisted
 * turn) degrades to a small inline notice instead of unmounting the whole
 * transcript — which previously looked like "switching sessions is broken".
 */
export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }
  static getDerivedStateFromError(error) {
    return { error };
  }
  componentDidUpdate(prevProps) {
    // reset when the wrapped key/content changes (e.g. new session loaded)
    if (prevProps.resetKey !== this.props.resetKey && this.state.error) {
      this.setState({ error: null });
    }
  }
  render() {
    if (this.state.error) {
      return (
        <div className="agent-error">
          Couldn’t render this part of the message.
        </div>
      );
    }
    return this.props.children;
  }
}
