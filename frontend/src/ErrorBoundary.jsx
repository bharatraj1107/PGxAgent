import React from "react";

export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, message: "" };
  }

  static getDerivedStateFromError(error) {
    return {
      hasError: true,
      message: error?.message || "Unexpected application error",
    };
  }

  componentDidCatch(error, info) {
    if (typeof console !== "undefined" && console.error) {
      console.error("PGxAI UI ErrorBoundary:", error, info);
    }
  }

  render() {
    if (this.state.hasError) {
      return (
        <div
          role="alert"
          style={{
            minHeight: "100vh",
            display: "grid",
            placeItems: "center",
            padding: 20,
            background: "#0a0f1e",
            color: "#e2e8f0",
          }}
        >
          <div className="card" style={{ maxWidth: 480, width: "100%", borderColor: "#ef4444" }}>
            <h2 style={{ marginTop: 0, color: "#fca5a5" }}>Application Display Error</h2>
            <p style={{ fontSize: 13.5, color: "#cbd5e1" }}>
              PGxAI Clinical Decision Support encountered an unexpected interface error. Saved patient data on the server is unaffected.
            </p>
            {this.state.message && (
              <div className="pre" style={{ marginBottom: 14, padding: 8, background: "#0b1220", borderRadius: 6 }}>
                {this.state.message}
              </div>
            )}
            <button
              type="button"
              className="btn"
              onClick={() => window.location.reload()}
            >
              Reload Application
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
