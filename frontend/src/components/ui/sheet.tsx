import { cn } from "cn";
import { XIcon } from "lucide-react";
import { Dialog } from "radix-ui";
import type { ComponentProps } from "react";
import { Button } from "@/components/ui/button";

/*
 * Panel that slides in from the side, based on shadcn/ui. It holds the menu on small screens.
 *
 * Radix does the difficult part: the focus stays inside while it is open, Escape closes it, and
 * afterwards the focus returns to the button that opened it.
 */

/** Holds the state "open" or "closed". */
export const Sheet = Dialog.Root;

/** Wraps the button that opens the panel. */
export const SheetTrigger = Dialog.Trigger;

/** Wraps something that closes the panel, for example a link in a menu. */
export const SheetClose = Dialog.Close;

interface SheetContentProps extends Omit<ComponentProps<typeof Dialog.Content>, "title"> {
  /** Heading of the panel. Screen readers announce it when the panel opens. */
  title: string;
  side?: "left" | "right";
}

/** The panel itself, with its heading and a button to close it. */
export function SheetContent({
  title,
  side = "right",
  className,
  children,
  ...props
}: SheetContentProps) {
  return (
    <Dialog.Portal>
      <Dialog.Overlay className="fixed inset-0 z-50 bg-black/50 data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0" />
      <Dialog.Content
        // There is no description, and Radix wants to know that this is on purpose.
        aria-describedby={undefined}
        className={cn(
          "fixed inset-y-0 z-50 flex w-[min(20rem,85vw)] flex-col bg-background text-foreground shadow-overlay duration-200 data-[state=closed]:animate-out data-[state=open]:animate-in",
          side === "right"
            ? "right-0 data-[state=closed]:slide-out-to-right data-[state=open]:slide-in-from-right"
            : "left-0 data-[state=closed]:slide-out-to-left data-[state=open]:slide-in-from-left",
          className,
        )}
        {...props}
      >
        <div className="flex h-16 shrink-0 items-center justify-between border-b pr-2 pl-5">
          <Dialog.Title className="font-display text-xl font-semibold">
            {title}
          </Dialog.Title>
          <Dialog.Close asChild>
            <Button variant="ghost" size="icon" aria-label="Close menu">
              <XIcon />
            </Button>
          </Dialog.Close>
        </div>
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  );
}
