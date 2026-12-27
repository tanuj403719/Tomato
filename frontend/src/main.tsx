import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "@/App";
import "@/index.css";

const root = document.getElementById("root");
if (!root) throw new Error('index.html has no element with the id "root"');

// StrictMode runs every component twice during development, to reveal hidden mistakes. In the
// finished build it does nothing.
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
