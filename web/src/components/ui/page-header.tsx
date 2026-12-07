import * as React from "react";
import { cn } from "@/lib/utils";
import { useT } from "@/i18n";

export interface PageHeaderProps {
  title: string;
  description?: string;
  breadcrumbs?: { label: string; href?: string }[];
  actions?: React.ReactNode;
  className?: string;
  wrapActions?: boolean;
}

export function PageHeader({ title, description, breadcrumbs, actions, className, wrapActions }: PageHeaderProps) {
  const { tl } = useT();
  return (
    <div className={cn("mb-6", className)}>
      {breadcrumbs && breadcrumbs.length > 0 && (
        <nav aria-label={tl({ zh: "面包屑", en: "Breadcrumb" })} className="mb-2">
          <ol className="flex items-center gap-1.5 text-xs text-muted-foreground">
            {breadcrumbs.map((crumb, i) => (
              <li key={i} className="flex items-center gap-1.5">
                {i > 0 && <span className="opacity-50">/</span>}
                {crumb.href ? (
                  <a href={crumb.href} className="hover:text-foreground">
                    {crumb.label}
                  </a>
                ) : (
                  <span className={i === breadcrumbs.length - 1 ? "text-foreground" : ""}>{crumb.label}</span>
                )}
              </li>
            ))}
          </ol>
        </nav>
      )}
      <div className={cn("flex items-start justify-between gap-4", wrapActions && "flex-wrap gap-y-2 sm:flex-nowrap")}>
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight text-foreground">{title}</h1>
          {description && <p className="mt-1 text-sm text-muted-foreground">{description}</p>}
        </div>
        {actions && <div className={cn("flex items-center gap-2", wrapActions ? "max-w-full flex-wrap sm:shrink-0" : "shrink-0")}>{actions}</div>}
      </div>
    </div>
  );
}
