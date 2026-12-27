import { cn } from "cn";
import { Play } from "lucide-react";
import { useMemo } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { describePreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";

interface ScenarioCardProps {
  scenario: ScenarioDefinition;
  /** The main demonstration gets more room and the red button. */
  isMain?: boolean;
  /** True while a scenario is running, here or in another tab. */
  isLocked: boolean;
  onStart: (scenario: ScenarioDefinition) => void;
}

/** One scenario: what it shows, what it needs, and the button that starts it. */
export function ScenarioCard({
  scenario,
  isMain = false,
  isLocked,
  onStart,
}: ScenarioCardProps) {
  const titleId = `scenario-${scenario.id}`;
  const steps = useMemo(() => scenario.createSteps(), [scenario]);
  return (
    <Card aria-labelledby={titleId} className="flex flex-col">
      <CardHeader>
        <CardTitle id={titleId} className={cn(isMain && "text-2xl")}>
          {scenario.name}
        </CardTitle>
        {isMain && <Badge>Start with this one</Badge>}
      </CardHeader>
      <div
        className={cn(
          "flex grow flex-col gap-5 p-5",
          isMain && "lg:grid lg:grid-cols-[minmax(0,1fr)_20rem] lg:gap-x-10",
        )}
      >
        <div className="grow">
          <p className="text-sm font-medium">{scenario.concept}</p>
          <p className="mt-1.5 max-w-prose text-sm text-muted-foreground">
            {scenario.description}
          </p>
          <details className="mt-3 text-sm">
            <summary className="w-fit cursor-pointer rounded-sm underline decoration-border-strong underline-offset-4">
              What happens in {steps.length} steps
            </summary>
            <ol className="mt-2 list-decimal space-y-1 pl-6 text-muted-foreground">
              {steps.map(({ title }) => (
                <li key={title}>{title}</li>
              ))}
            </ol>
          </details>
        </div>
        <div>
          <p className="text-sm">
            <span className="font-medium">Takes about {scenario.expectedSeconds} s.</span>{" "}
            <span className="text-muted-foreground">
              It is stopped after {scenario.maximumSeconds} s at the latest.
            </span>
          </p>
          <p className="mt-3 text-sm font-medium">Before the start</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-sm text-muted-foreground">
            {describePreconditions(scenario).map((text) => (
              <li key={text}>{text}</li>
            ))}
          </ul>
          <Button
            variant={isMain ? "primary" : "outline"}
            className="mt-5 w-full sm:w-auto"
            disabled={isLocked}
            onClick={() => onStart(scenario)}
          >
            <Play aria-hidden="true" />
            Start <span className="sr-only">{scenario.name}</span>
          </Button>
        </div>
      </div>
    </Card>
  );
}
