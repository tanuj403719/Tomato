/**
 * The roles that the backend knows. Same as `ActorRole` in app/core/security.py.
 *
 * There is no role for operators or administrators.
 */
export type ActorRole = "CUSTOMER" | "RESTAURANT" | "RIDER";
