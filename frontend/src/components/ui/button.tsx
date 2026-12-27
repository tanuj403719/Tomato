import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "cn";
import { Slot } from "radix-ui";
import type { ComponentProps } from "react";

/** The looks of a button. `cva` returns the CSS classes for a chosen variant and size. */
const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center gap-2 rounded-md font-medium whitespace-nowrap transition-colors disabled:pointer-events-none disabled:opacity-60 [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        /** The one main action of a page. */
        primary: "bg-primary text-primary-foreground hover:bg-primary-hover",
        /** Other actions. */
        outline: "border border-border-strong bg-card text-foreground hover:bg-muted",
        /** Unobtrusive actions, such as the menu button. */
        ghost: "text-foreground hover:bg-muted",
      },
      size: {
        sm: "h-9 px-3 text-sm",
        md: "h-11 px-5 text-base",
        /** Square, for a single icon. 44 pixels are easy to hit with a thumb. */
        icon: "size-11 [&_svg]:size-5",
      },
    },
    defaultVariants: { variant: "primary", size: "md" },
  },
);

interface ButtonProps
  extends ComponentProps<"button">, VariantProps<typeof buttonVariants> {
  /**
   * Gives the look to the child instead of creating a `<button>`. Needed for links: something
   * that opens another page must be an `<a>`, so "open in new tab" works.
   */
  asChild?: boolean;
}

/** Button of the design system, based on shadcn/ui. */
export function Button({
  className,
  variant,
  size,
  asChild = false,
  type,
  ...props
}: ButtonProps) {
  const Component = asChild ? Slot.Root : "button";
  return (
    <Component
      className={cn(buttonVariants({ variant, size }), className)}
      // Without a type, a button inside a form would send the form.
      type={asChild ? type : (type ?? "button")}
      {...props}
    />
  );
}
