import { StatusShape } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";

interface ErrorStateProps {
  /** What did not work, for example "The order could not be loaded". */
  title: string;
  /** The reason, usually the message of an `ApiError`. */
  message: string;
  /** Tries again. Without it, there is no button. */
  onRetry?: () => void;
}

/** Shown instead of content that could not be loaded. Screen readers read it at once. */
export function ErrorState({ title, message, onRetry }: ErrorStateProps) {
  return (
    <div role="alert" className="flex flex-col items-start gap-3 px-5 py-6">
      <p className="flex items-center gap-2 font-medium">
        <StatusShape tone="down" />
        {title}
      </p>
      <p className="text-sm text-muted-foreground">{message}</p>
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  );
}
