import React from "react";
import ReactDOM from "react-dom/client";
import AuditFixedApp from "./AuditFixedApp.jsx";
import ErrorBoundary from "./ErrorBoundary.jsx";
import "./styles.css";

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <ErrorBoundary>
      <AuditFixedApp />
    </ErrorBoundary>
  </React.StrictMode>
);
