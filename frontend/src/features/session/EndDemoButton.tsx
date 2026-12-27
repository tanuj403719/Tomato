import { useMutation } from "@tanstack/react-query";
import type { ApiError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { useDemoSession } from "@/features/session/DemoSessionContext";

/** Ends the demonstration, for example before somebody else uses this computer. */
export function EndDemoButton() {
  const { end } = useDemoSession();
  const { mutate, isPending, error } = useMutation<void, ApiError>({ mutationFn: end });
  return (
    <>
      <Button variant="outline" size="sm" disabled={isPending} onClick={() => mutate()}>
        {isPending ? "Ending…" : "End demo"}
      </Button>
      {error && (
        <p role="alert" className="basis-full text-sm text-status-down">
          {error.message}
        </p>
      )}
    </>
  );
}
