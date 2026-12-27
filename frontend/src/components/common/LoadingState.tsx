import { Skeleton } from "@/components/ui/skeleton";

interface LoadingStateProps {
  /** What is loading, for screen readers, for example "Loading orders". */
  label: string;
  /** Number of grey lines, about as many as the content will have. */
  lines?: number;
}

/** Shown while content is on its way. */
export function LoadingState({ label, lines = 3 }: LoadingStateProps) {
  return (
    <div role="status" className="flex flex-col gap-3 px-5 py-6">
      <span className="sr-only">{label}</span>
      {Array.from({ length: lines }, (_, index) => (
        <Skeleton key={index} className="h-5 w-full last:w-2/3" />
      ))}
    </div>
  );
}
