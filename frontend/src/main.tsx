import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./index.css";
import { DisplayCurrencyProvider } from "./lib/displayCurrency";
import { I18nProvider } from "./lib/i18n";
import { applyTheme, watchSystemTheme } from "./lib/theme";
import { PyodideGate } from "./pyodide/PyodideGate";

// A cached answer stays fresh until one of this client's writes invalidates it (lib/api.ts).
// With the default staleTime of 0 every view that mounted refetched the same GETs, and in
// the browser build the one Pyodide worker served those ahead of the first chart.
// NOTE: a change from another tab on the same server, or a seed run, shows only after a reload.
const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } });

applyTheme();
watchSystemTheme();

const rootElement = document.getElementById("root");
if (!rootElement) throw new Error("missing #root element");
createRoot(rootElement).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <DisplayCurrencyProvider>
          <PyodideGate>
            <App />
          </PyodideGate>
        </DisplayCurrencyProvider>
      </I18nProvider>
    </QueryClientProvider>
  </StrictMode>,
);
