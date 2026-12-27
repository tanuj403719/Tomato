import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { loadEnv, type ProxyOptions } from "vite";
import { defineConfig } from "vitest/config";
import { readConfig } from "./src/config/readConfig.ts";

/**
 * Creates the rules of the development proxy.
 *
 * The browser only talks to the website on port 5173. Vite passes requests for the backend on
 * and returns the answer. For the browser, everything has one address, so it needs no CORS
 * permission. In production, Nginx does the same (nginx.conf).
 *
 * @param target - Address of the backend.
 */
function createProxy(target: string): Record<string, ProxyOptions> {
  return {
    // A key that starts with ^ is a regular expression. /docs is the page on which everybody can read
    // and try the API. It needs /openapi.json. The list in nginx.conf must be the same.
    "^/(api|health|docs|openapi\\.json)(/|\\?|$)": {
      target,
      configure: (proxy) => {
        // If the backend is not running, Vite would answer 500, as if the backend had
        // crashed. Nginx answers 502 "Bad Gateway", so we do the same here.
        proxy.on("error", (_error, _request, response) => {
          if ("writeHead" in response && !response.headersSent) {
            response.writeHead(502, { "Content-Type": "text/plain" });
            response.end("Bad Gateway");
          }
        });
        // If the backend disappears in the middle of an answer, the browser must notice it. A
        // live connection would otherwise stay open and silent. Nginx closes it as well.
        proxy.on("proxyRes", (answer, _request, response) => {
          answer.on("close", () => {
            if (!answer.complete) response.destroy();
          });
        });
      },
    },
  };
}

/** Settings of Vite (development server and build) and Vitest (tests). */
export default defineConfig(({ mode }) => {
  // Reads the .env files. The last argument says which names are loaded. Only names that start
  // with VITE_ can reach the browser, whatever is loaded here.
  const env = loadEnv(mode, import.meta.dirname, ["VITE_", "BACKEND_"]);
  // Stops at once if a setting is wrong, instead of building a website that cannot start.
  readConfig(env);

  return {
    plugins: [react(), tailwindcss()],
    resolve: {
      alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
    },
    server: {
      port: 5173,
      // Fail if the port is taken. Otherwise Vite would quietly choose another one.
      strictPort: true,
      proxy: createProxy(env.BACKEND_URL || "http://127.0.0.1:8000"),
    },
    // "npm run preview" uses the same proxy as the development server.
    preview: { port: 4173, strictPort: true },
    build: {
      // Vite warns above 500 kB. The libraries are 503 kB, or 164 kB compressed, as they are sent.
      // Large ones that only some pages need, such as the map, have a file of their own.
      chunkSizeWarningLimit: 550,
      rolldownOptions: {
        output: {
          // Libraries go into a file of their own. They change rarely, so browsers can keep it
          // while our own code changes with every release.
          codeSplitting: {
            groups: [
              // Loaded when the first map is shown. Visitors of the landing page do not wait
              // for it. The higher priority keeps it out of the group below.
              {
                name: "map",
                test: /node_modules[\\/](leaflet|react-leaflet|@react-leaflet)[\\/]/,
                priority: 2,
              },
              { name: "libraries", test: /node_modules/, priority: 1 },
            ],
          },
        },
      },
    },
    test: {
      // jsdom imitates a browser, so components can be tested without opening one.
      environment: "jsdom",
      setupFiles: ["./src/test/setup.ts"],
      // The tests in e2e/ need a real browser. Playwright runs them.
      include: ["src/**/*.test.{ts,tsx}"],
      // Tests must not depend on the personal .env.local of a developer.
      env: {
        VITE_API_BASE_URL: "",
        VITE_API_TIMEOUT_MS: "",
        VITE_HEALTH_POLL_INTERVAL_MS: "",
        VITE_RIDER_LOCATION_INTERVAL_MS: "",
        VITE_RIDER_SPEED_KMH: "",
        VITE_MAP_TILE_URL: "",
        VITE_MAP_ATTRIBUTION: "",
      },
    },
  };
});
