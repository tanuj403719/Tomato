import { cn } from "cn";
import { ChevronDown } from "lucide-react";
import { useId, type ComponentProps, type ReactNode } from "react";

/** Look of every control that takes a value. The dark frame has enough contrast to be found. */
const controlClasses =
  "h-11 w-full min-w-0 rounded-md border border-border-strong bg-card px-3 text-base text-foreground aria-invalid:border-status-down disabled:opacity-60";

/** What all fields have in common. */
interface FieldOptions {
  label: string;
  /** Help below the field. */
  hint?: ReactNode;
  /** What is wrong with the value. */
  error?: string;
}

interface FieldProps extends FieldOptions {
  id: string;
  className?: string;
  children: ReactNode;
}

/** Label above, help and error below a control. */
function Field({ id, label, hint, error, className, children }: FieldProps) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      {children}
      {hint && (
        <p id={`${id}-hint`} className="text-sm text-muted-foreground">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="text-sm font-medium text-status-down">
          {error}
        </p>
      )}
    </div>
  );
}

/**
 * Connects a control with its texts, so a screen reader reads help and error together with the
 * name of the field.
 */
function describeControl(id: string, { hint, error }: FieldOptions) {
  const ids = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean);
  return {
    id,
    "aria-invalid": error ? true : undefined,
    "aria-describedby": ids.length > 0 ? ids.join(" ") : undefined,
  };
}

/** A line of text with its label. */
export function TextField({
  label,
  hint,
  error,
  className,
  ...props
}: FieldOptions & ComponentProps<"input">) {
  const id = useId();
  return (
    <Field id={id} label={label} hint={hint} error={error} className={className}>
      <input
        className={controlClasses}
        {...describeControl(id, { label, hint, error })}
        {...props}
      />
    </Field>
  );
}

/** A list to choose from, with its label. The options are the children. */
export function SelectField({
  label,
  hint,
  error,
  className,
  children,
  ...props
}: FieldOptions & ComponentProps<"select">) {
  const id = useId();
  return (
    <Field id={id} label={label} hint={hint} error={error} className={className}>
      <div className="relative">
        {/* The arrow of the browser touches the frame, so we draw our own. */}
        <select
          className={cn(controlClasses, "appearance-none pr-10")}
          {...describeControl(id, { label, hint, error })}
          {...props}
        >
          {children}
        </select>
        <ChevronDown
          aria-hidden="true"
          className="pointer-events-none absolute top-3.5 right-3 size-4 text-muted-foreground"
        />
      </div>
    </Field>
  );
}
