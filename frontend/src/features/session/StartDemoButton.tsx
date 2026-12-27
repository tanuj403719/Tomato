import { useMutation } from "@tanstack/react-query";
import type { ApiError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { useDemoSession } from "@/features/session/DemoSessionContext";

/**
 * Starts the demonstration. Everybody may do that, and nothing has to be entered.
 *
 * The server limits how many can be started. If a limit is reached, its answer is shown here.
 */
export function StartDemoButton() {
  const { start } = useDemoSession();
  const { mutate, isPending, error } = useMutation<void, ApiError>({ mutationFn: start });
  return (
    <>
      <Button disabled={isPending} onClick={() => mutate()}>
        {isPending ? "Starting…" : "Start demo"}
      </Button>
      {error && (
        <p role="alert" className="mt-3 text-sm font-medium text-status-down">
          {error.message}
        </p>
      )}
    </>
  );
}
