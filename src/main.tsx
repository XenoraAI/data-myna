import { APP_TITLE } from "./lib/name";
import { Tooltip } from "radix-ui";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app";
import "./styles.css";

addEventListener("keydown", (e) => { if (e.key === "Tab") document.documentElement.dataset.tabbing = ""; }, true);
addEventListener("pointerdown", () => { delete document.documentElement.dataset.tabbing; }, true);

document.title = APP_TITLE;
createRoot(document.getElementById("root")!).render(
  <StrictMode><Tooltip.Provider delayDuration={500}><App /></Tooltip.Provider></StrictMode>,
);
