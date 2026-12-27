import type { ReactNode } from "react";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

interface PageHeaderProps {
  /** Name of the page. Also shown in the browser tab. */
  title: string;
  /** One or two sentences about the purpose of the page. */
  description: string;
  /** Badge or button on the right side. */
  aside?: ReactNode;
}

/** Heading of every page except the landing page. */
export function PageHeader({ title, description, aside }: PageHeaderProps) {
  useDocumentTitle(title);
  return (
    <header className="flex flex-wrap items-start justify-between gap-x-8 gap-y-3">
      <div className="max-w-2xl">
        <h1 className="text-4xl font-bold">{title}</h1>
        <p className="mt-2 text-muted-foreground">{description}</p>
      </div>
      {aside}
    </header>
  );
}
