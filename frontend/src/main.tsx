import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./index.css";
import { DisplayCurrencyProvider } from "./lib/displayCurrency";
import { I18nProvider } from "./lib/i18n";
import { applyTheme, watchSystemTheme } from "./lib/theme";
import { PyodideGate } from "./pyodide/PyodideGate";

// Data changes only through this client's own mutations, and each one invalidates what it
// touches (lib/api.ts), so a cached answer is never stale on its own. With the default
// staleTime of 0 every view that mounted refetched the same GETs, and in the browser build
// the one Pyodide worker served those ahead of the first chart.
const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: Infinity, refetchOnWindowFocus: false } },
});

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
