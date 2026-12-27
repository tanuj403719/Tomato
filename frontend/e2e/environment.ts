/*
 * Where the tests find the system. Without any settings, it is the isolated copy that
 * "python -m load_testing stack" starts.
 */

/** Whether Playwright has to start the copy itself. */
export const isOwnStack = !process.env.E2E_BASE_URL;

/** Address of the website. */
export const BASE_URL = process.env.E2E_BASE_URL ?? "http://127.0.0.1:4200";

/**
 * Whether the certificate may be one that nobody has signed. Only for a trial of the production
 * containers on the own computer. A public server must pass the tests without this.
 */
export const ALLOWS_OWN_CERTIFICATE = process.env.E2E_OWN_CERTIFICATE === "1";

/**
 * Address of the control server of the copy, or null for a system that has none. It reads records
 * directly from PostgreSQL and can stop programs. See load_testing/stack.py.
 */
export const CONTROL_URL = isOwnStack ? "http://127.0.0.1:4191" : null;

/** Code that starts a demo. This one is valid only in the isolated copy, so it is no secret. */
export const ACCESS_CODE = process.env.E2E_ACCESS_CODE ?? "code-for-browser-tests";
