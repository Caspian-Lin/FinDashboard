import { useId, useLayoutEffect, useRef, type ReactNode } from "react";
import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useT } from "@/i18n";
import { cn } from "@/lib/utils";
import { readWorkbenchState, useWorkbenchState, writeWorkbenchState } from "@/lib/workbench-state";

export function MasterDetailLayout({
  storageKey,
  sidebar,
  children,
}: {
  storageKey: string;
  sidebar: ReactNode;
  children: ReactNode;
}) {
  const { tl } = useT();
  const sidebarId = useId();
  const [visibility, setVisibility] = useWorkbenchState(storageKey + ":sidebar", "expanded");
  const collapsed = visibility === "collapsed";

  return (
    <div className={cn(
      "grid min-w-0 grid-cols-1 items-start gap-4",
      !collapsed && "lg:grid-cols-[minmax(16rem,20rem)_minmax(0,1fr)]",
    )}>
      <div className="min-w-0 space-y-2 lg:sticky lg:top-0">
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="gap-2 bg-card"
          aria-expanded={!collapsed}
          aria-controls={sidebarId}
          onClick={() => setVisibility(collapsed ? "expanded" : "collapsed")}
        >
          {collapsed ? <PanelLeftOpen className="size-4" /> : <PanelLeftClose className="size-4" />}
          {collapsed
            ? tl({ zh: "展开列表", en: "Expand lists" })
            : tl({ zh: "折叠列表", en: "Collapse lists" })}
        </Button>
        <div
          id={sidebarId}
          hidden={collapsed}
          className="max-h-[max(12rem,calc(100dvh-8rem))] min-w-0 space-y-3 overflow-y-auto overscroll-contain scrollbar-thin"
        >
          {sidebar}
        </div>
      </div>
      <div className="min-w-0" data-master-detail>{children}</div>
    </div>
  );
}

/** Keep headers and controls outside the independently scrollable list body. */
export function MasterList({
  title,
  count,
  actions,
  toolbar,
  children,
  listKey,
}: {
  title: ReactNode;
  count?: number;
  actions?: ReactNode;
  toolbar?: ReactNode;
  children: ReactNode;
  listKey: string;
}) {
  const titleId = useId();
  const scroller = useRef<HTMLDivElement>(null);
  const rows = useRef<HTMLDivElement>(null);
  const restoring = useRef(true);
  const storageKey = listKey + ":scroll";

  useLayoutEffect(() => {
    const element = scroller.current;
    const content = rows.current;
    if (!element || !content) return;
    const saved = Number(readWorkbenchState(storageKey));
    restoring.current = Number.isFinite(saved) && saved > 0;
    if (!restoring.current) return;
    const restore = () => {
      if (restoring.current && element.clientHeight && element.scrollHeight - element.clientHeight >= saved) {
        restoring.current = false;
        element.scrollTop = saved;
      }
    };
    restore();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(restore);
    observer?.observe(element);
    observer?.observe(content);
    return () => observer?.disconnect();
  }, [storageKey]);

  return (
    <Card className="min-w-0">
      <CardHeader className="px-3 pb-2 pt-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle id={titleId} className="flex min-w-0 flex-wrap items-center gap-1.5 text-base">
            {title}
            {typeof count === "number" && (
              <span className="text-xs font-normal text-muted-foreground">{count}</span>
            )}
          </CardTitle>
          {actions && (
            <div className="ml-auto flex max-w-full flex-wrap items-center justify-end gap-1.5">
              {actions}
            </div>
          )}
        </div>
        {toolbar && <div className="mt-2">{toolbar}</div>}
      </CardHeader>
      <CardContent className="p-2 pt-0">
        <div
          ref={scroller}
          tabIndex={0}
          role="region"
          aria-labelledby={titleId}
          onScroll={(event) => {
            const element = event.currentTarget;
            if (!element.clientHeight) return;
            restoring.current = false;
            writeWorkbenchState(storageKey, String(element.scrollTop));
          }}
          className="max-h-[max(9rem,calc(100dvh-18rem))] overflow-auto overscroll-y-contain rounded-sm scrollbar-thin focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
        >
          <div className="space-y-2 p-0.5" ref={rows}>{children}</div>
        </div>
      </CardContent>
    </Card>
  );
}

export function MasterListItem({
  selected,
  onClick,
  children,
  className,
}: {
  selected?: boolean;
  onClick?: () => void;
  children: ReactNode;
  className?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={selected}
      className={cn(
        "block w-full min-w-0 rounded-md border border-border px-3 py-2 text-left transition-colors hover:bg-accent focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring",
        selected && "border-primary bg-accent ring-1 ring-primary/40",
        className,
      )}
    >
      {children}
    </button>
  );
}
