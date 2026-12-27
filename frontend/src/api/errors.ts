import axios from "axios";
import type { ErrorResponse, ValidationProblem } from "@/types/api";

/**
 * What went wrong, in one word:
 *
 * - `network`: no answer at all. The server is down, or there is no internet.
 * - `timeout`: we stopped waiting. The server may still have done the work!
 * - `cancelled`: we ended the request ourselves, for example because the page was left.
 * - `http`: the server answered with an error status such as 404.
 * - `unexpected`: an answer that we cannot understand, or a mistake in our own code.
 */
export type ApiErrorKind = "network" | "timeout" | "cancelled" | "http" | "unexpected";

/** An invalid field and the reason, ready to be shown beside a form field. */
export interface FieldError {
  /** For example "delivery_location.lat". */
  field: string;
  message: string;
}

/** Everything needed to create an `ApiError`. */
interface ApiErrorDetails {
  kind: ApiErrorKind;
  message: string;
  status?: number | null;
  fieldErrors?: FieldError[];
}

/**
 * The only kind of error that leaves the API layer.
 *
 * Without it, every page would need to know how Axios, FastAPI and proxies describe their
 * errors.
 *
 * It deliberately does not keep the original Axios error: that contains the whole request,
 * including the Authorization header. Whoever logs an `ApiError` cannot leak a token.
 */
export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  /** HTTP status of the answer, or null if there was none. */
  readonly status: number | null;
  /** Invalid fields of a 422 answer, otherwise empty. */
  readonly fieldErrors: FieldError[];

  constructor({ kind, message, status = null, fieldErrors = [] }: ApiErrorDetails) {
    super(message);
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
    this.fieldErrors = fieldErrors;
  }

  /**
   * Whether the same READING request may work a moment later.
   *
   * True if the server was not reached or was busy, false if it refused the request: a 404
   * stays a 404. For requests that change something, this does not say that a repetition is
   * safe.
   */
  get isTemporary(): boolean {
    if (this.kind === "network" || this.kind === "timeout") return true;
    return this.status !== null && [502, 503, 504].includes(this.status);
  }
}

/**
 * Whether the server may have done the work although the request failed.
 *
 * A clear "no" (400 to 499) means that nothing happened. In every other case we cannot know: the
 * answer may have been lost on its way back. Whoever repeats such a request must send the same
 * idempotency key.
 */
export function isOutcomeUnknown(error: ApiError): boolean {
  return error.status === null || error.status >= 500;
}

/** Sentences for answers without a usable explanation, for example from a proxy. */
const STATUS_MESSAGES: Record<number, string> = {
  401: "Please sign in again.",
  403: "This is not allowed.",
  404: "This does not exist.",
  409: "This is not possible in the current state.",
  422: "Some values are not valid.",
  429: "Too many requests. Please wait a moment.",
  502: "The API is not reachable.",
  503: "The API is temporarily unavailable.",
  504: "The API did not answer in time.",
};

/**
 * Checks whether a body has the error format of our backend.
 *
 * A proxy may answer with an HTML page instead, and then `body.detail` would fail.
 */
function isErrorResponse(body: unknown): body is ErrorResponse {
  if (typeof body !== "object" || body === null || !("detail" in body)) return false;
  return typeof body.detail === "string" || Array.isArray(body.detail);
}

/**
 * Translates an invalid field of FastAPI.
 *
 * The first part of the path only says where the field was ("body", "path", "query"), so it
 * is left out: `["body", "delivery_location", "lat"]` becomes "delivery_location.lat".
 */
function toFieldError({ loc, msg }: ValidationProblem): FieldError {
  return { field: loc.slice(1).join("."), message: msg };
}

/**
 * Translates an answer with an error status.
 *
 * @param status - HTTP status of the answer.
 * @param body - Its content, which can be anything.
 */
function fromResponse(status: number, body: unknown): ApiError {
  const fallback = STATUS_MESSAGES[status] ?? `The API answered with status ${status}.`;
  if (!isErrorResponse(body)) {
    return new ApiError({ kind: "http", status, message: fallback });
  }
  if (typeof body.detail === "string") {
    return new ApiError({ kind: "http", status, message: body.detail });
  }
  return new ApiError({
    kind: "http",
    status,
    message: fallback,
    fieldErrors: body.detail.map(toFieldError),
  });
}

/**
 * Turns anything that was thrown during a request into an `ApiError`.
 *
 * @param error - The caught value. In JavaScript it can be anything, hence `unknown`.
 * @returns The same error if it is an `ApiError` already, otherwise a new one.
 */
export function toApiError(error: unknown): ApiError {
  if (error instanceof ApiError) return error;
  // Must come before the next check: a cancelled request is an Axios error as well.
  if (axios.isCancel(error)) {
    return new ApiError({ kind: "cancelled", message: "The request was cancelled." });
  }
  if (axios.isAxiosError(error)) {
    if (error.response) return fromResponse(error.response.status, error.response.data);
    if (error.code === "ECONNABORTED" || error.code === "ETIMEDOUT") {
      return new ApiError({
        kind: "timeout",
        message: "The API did not answer in time.",
      });
    }
    return new ApiError({ kind: "network", message: "The API is not reachable." });
  }
  return new ApiError({
    kind: "unexpected",
    message: "Something unexpected went wrong.",
  });
}
