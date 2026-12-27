import { Fragment, type ReactNode } from "react";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import { Card } from "@/components/ui/card";
import { useDemoSession } from "@/features/session/DemoSessionContext";
import { StartDemoButton } from "@/features/session/StartDemoButton";

/**
 * Shows its content only while a demo session is running, and otherwise how to start one.
 *
 * It is a convenience, not a protection: without a valid token, the backend refuses every request
 * anyway.
 */
export function RequireDemo({ children }: { children: ReactNode }) {
  const { demo } = useDemoSession();
  switch (demo.status) {
    case "loading":
      return (
        <Card>
          <LoadingState label="Looking for your demo session" />
        </Card>
      );
    case "error":
      return (
        <Card>
          <ErrorState
            title="The demo session could not be loaded"
            message={demo.message}
            onRetry={demo.retry}
          />
        </Card>
      );
    case "disabled":
      return (
        <Notice tone="unknown">
          <p className="font-medium">Demo mode is switched off on this server.</p>
          <p className="text-muted-foreground">
            This portal needs it, because Tomato Live has no user accounts.
          </p>
        </Notice>
      );
    case "none":
      return (
        <Card aria-labelledby="start-demo-title" className="p-5">
          <h2 id="start-demo-title" className="text-xl font-semibold">
            {demo.hasEnded ? "The demo session has ended" : "Start a demo session first"}
          </h2>
          <p className="mt-1 mb-5 max-w-prose text-sm text-muted-foreground">
            {demo.hasEnded
              ? "Its orders are no longer available here. A new session starts with new customers, restaurants and riders."
              : "You get three customers, three restaurants and three riders of your own for a limited time."}
          </p>
          <StartDemoButton />
        </Card>
      );
    case "active":
      return (
        // The key makes React start again with empty forms when the session is another one.
        <Fragment key={demo.sessionId}>
          {demo.wasReplaced && (
            <Notice tone="warning" className="mb-6">
              Another demo session was started in this browser. This page now shows the
              new one.
            </Notice>
          )}
          {children}
        </Fragment>
      );
  }
}
