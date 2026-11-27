import "@mantine/core/styles.css";
import "./styles.css";
import { createTheme, MantineProvider } from "@mantine/core";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { App } from "./app";

const theme = createTheme({
  colors: {
    ink: [
      "#f5f5f5",
      "#e9e9ea",
      "#d3d3d5",
      "#adadb1",
      "#85858a",
      "#65656b",
      "#444448",
      "#222225",
      "#171719",
      "#101012",
    ],
  },
  primaryColor: "ink",
  primaryShade: 7,
  defaultRadius: "md",
  fontFamily:
    'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
  fontFamilyMonospace: '"SF Mono", "IBM Plex Mono", Consolas, monospace',
  headings: { fontWeight: "650" },
});

createRoot(document.getElementById("root")!).render(
  <MantineProvider theme={theme} forceColorScheme="light">
    <BrowserRouter basename={new URL(document.baseURI).pathname}>
      <App />
    </BrowserRouter>
  </MantineProvider>,
);
