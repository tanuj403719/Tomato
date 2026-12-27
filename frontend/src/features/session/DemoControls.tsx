import { useDemoSession } from "@/features/session/DemoSessionContext";
import { DemoTimeLeft } from "@/features/session/DemoTimeLeft";
import { EndDemoButton } from "@/features/session/EndDemoButton";
import { shortId } from "@/lib/format";

/**
 * Right side of a heading: how long the demo lasts, and the button to end it. Without a demo, it
 * shows nothing.
 *
 * @param showsScope - Also names the demo. The control center needs that, because all of its
 *   numbers belong to exactly this one.
 */
export function DemoControls({ showsScope = false }: { showsScope?: boolean }) {
  const { demo } = useDemoSession();
  if (demo.status !== "active") return null;
  return (
    <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
      {showsScope && (
        <span title={demo.sessionId}>
          Only your demo{" "}
          <span className="font-medium text-foreground">{shortId(demo.sessionId)}</span>
        </span>
      )}
      <span className="tabular-nums">
        <DemoTimeLeft />
      </span>
      <EndDemoButton />
    </div>
  );
}
