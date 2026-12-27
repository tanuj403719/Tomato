import { CONTROL_URL } from "./environment.ts";

/**
 * Runs once after all tests, and fails if any business rule is broken in the database: for example
 * two riders for one order, a rider with too many orders, or an order that was paid twice.
 */
export default async function checkGuarantees() {
  if (!CONTROL_URL) return;
  const answer = await fetch(`${CONTROL_URL}/violations`);
  const violations = (await answer.json()) as Record<string, number>;
  if (Object.keys(violations).length) {
    throw new Error(`Broken business rules: ${JSON.stringify(violations)}`);
  }
  console.log("All business rules hold for the orders of all tests.");
}
