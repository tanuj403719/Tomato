import { readConfig } from "@/config/readConfig";

/**
 * The settings of this website.
 *
 * Vite replaces `import.meta.env` with the real values while it builds the files. So the
 * values are fixed after the build, and every visitor can read them.
 */
export const config = readConfig(import.meta.env);
