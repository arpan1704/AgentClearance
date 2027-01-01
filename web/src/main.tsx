import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { chooseSource } from "./api";
import { App } from "./App";
import "./styles.css";

const root = document.getElementById("root");
if (root) {
  void chooseSource().then(({ source, demo }) =>
    createRoot(root).render(
      <StrictMode>
        <App source={source} demo={demo} />
      </StrictMode>,
    ),
  );
}
