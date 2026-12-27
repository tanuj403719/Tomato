import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import type { ApiError } from "@/api/errors";
import { Button } from "@/components/ui/button";
import { TextField } from "@/components/ui/field";
import { useDemoSession } from "@/features/session/DemoSessionContext";

/**
 * Asks for the access code and starts the demonstration.
 *
 * The code is not part of the website. Everything in the files of a website can be read by every
 * visitor, however well it is hidden, so only the server can know it.
 */
export function StartDemoForm() {
  const { start } = useDemoSession();
  const [code, setCode] = useState("");
  const { mutate, isPending, error } = useMutation<void, ApiError, string>({
    mutationFn: start,
  });

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        mutate(code.trim());
      }}
      className="flex max-w-md flex-wrap items-start gap-3"
    >
      <TextField
        label="Access code"
        // Dots instead of letters, because the screen may be on a projector.
        type="password"
        name="demo-access-code"
        autoComplete="off"
        required
        maxLength={200}
        value={code}
        onChange={(event) => setCode(event.target.value)}
        className="min-w-52 grow"
        hint="You receive it from the Tomato Live team."
      />
      <Button type="submit" disabled={isPending} className="mt-7">
        {isPending ? "Starting…" : "Start demo"}
      </Button>
      {error && (
        <p role="alert" className="basis-full text-sm font-medium text-status-down">
          {error.message}
        </p>
      )}
    </form>
  );
}
