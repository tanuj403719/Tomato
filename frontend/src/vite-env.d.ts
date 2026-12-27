/** Tells TypeScript which settings exist. Their values are always text. */
interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string;
  readonly VITE_API_TIMEOUT_MS?: string;
  readonly VITE_HEALTH_POLL_INTERVAL_MS?: string;
}
