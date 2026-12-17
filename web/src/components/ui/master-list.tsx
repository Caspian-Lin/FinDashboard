import {
  createContext, useContext, useId, useLayoutEffect, useRef, useState,
  type ReactNode, type UIEvent,
} from "react";
import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHeader, type PageHeaderProps } from "@/components/ui/page-header";
import { useT } from "@/i18n";
import { cn } from "@/lib/utils";
import { readWorkbenchState, useWorkbenchState, writeWorkbenchState } from "@/lib/workbench-state";

type Pane = "list" | "detail";
const SelectDetail = createContext<((button: HTMLButtonElement) => void) | null>(null);

function usePaneScroll(key: string) {
  const viewport = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const pending = useRef(0);

  useLayoutEffect(() => {
    const element = viewport.current;
    const body = content.current;
    if (!element || !body) return;
    pending.current = Number(readWorkbenchState(key)) || 0;
    element.scrollTop = 0;
    if (pending.current <= 0) return;

    const restore = () => {
      if (pending.current > 0 && element.clientHeight &&
          element.scrollHeight - element.clientHeight >= pending.current) {
        element.scrollTop = pending.current;
        pending.current = 0;
      }
    };
    restore();
    if (pending.current === 0 || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(restore);
    observer.observe(element);
    observer.observe(body);
    return () => observer.disconnect();
  }, [key]);

  const onScroll = ({ currentTarget }: UIEvent<HTMLDivElement>) => {
    if (!currentTarget.clientHeight || (pending.current && currentTarget.scrollTop === 0)) return;
    pending.current = 0;
    writeWorkbenchState(key, String(currentTarget.scrollTop));
  };
  return { viewport, content, onScroll };
}

export function MasterDetailLayout({
  storageKey,
  heading,
  navigation,
  sidebar,
  detailKey,
  linkedDetail,
  initialDetail = false,
  children,
}: {
  storageKey: string;
  heading: PageHeaderProps;
  navigation?: ReactNode;
  sidebar: ReactNode;
  detailKey?: string | number | null;
  linkedDetail?: string | null;
  initialDetail?: boolean;
  children: ReactNode;
}) {
  const { tl } = useT();
  const sidebarId = useId();
  const detailId = useId();
  const sidebarRef = useRef<HTMLElement>(null);
  const selectedButton = useRef<HTMLButtonElement>(null);
  const focusPane = useRef<Pane | null>(null);
  const [visibility, setVisibility] = useWorkbenchState(storageKey + ":sidebar", "expanded");
  const [mobilePane, setMobilePane] = useState<Pane>(initialDetail || linkedDetail ? "detail" : "list");
  const previousLink = useRef(linkedDetail);
  const collapsed = visibility === "collapsed";
  const detail = usePaneScroll(storageKey + ":detail:" + (detailKey ?? "") + ":scroll");

  useLayoutEffect(() => {
    if (linkedDetail && linkedDetail !== previousLink.current) setMobilePane("detail");
    previousLink.current = linkedDetail;
  }, [linkedDetail]);

  useLayoutEffect(() => {
    if (focusPane.current === "detail") {
      detail.viewport.current?.focus({ preventScroll: true });
    } else if (focusPane.current === "list") {
      const lastButton = selectedButton.current;
      const button = lastButton?.isConnected && lastButton.getAttribute("aria-pressed") === "true"
        ? lastButton
        : sidebarRef.current?.querySelector<HTMLButtonElement>('button[aria-pressed="true"]');
      const list = sidebarRef.current?.querySelector<HTMLElement>('[tabindex="0"]');
      (button ?? list)?.focus({ preventScroll: true });
    }
    focusPane.current = null;
  }, [detail.viewport, mobilePane]);

  function openDetail(button: HTMLButtonElement) {
    selectedButton.current = button;
    if (window.matchMedia?.("(width < 64rem)").matches) {
      focusPane.current = "detail";
    }
    setMobilePane("detail");
  }

  return (
    <div data-master-detail-page className="flex h-full min-h-0 min-w-0 flex-col">
      <PageHeader
        {...heading}
        wrapActions
        className={cn("mb-3 shrink-0", heading.className)}
        actions={
          <>
            {heading.actions}
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="hidden lg:inline-flex"
              aria-expanded={!collapsed}
              aria-controls={sidebarId}
              onClick={() => setVisibility(collapsed ? "expanded" : "collapsed")}
            >
              {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
              {collapsed ? tl({ zh: "展开列表", en: "Expand lists" }) : tl({ zh: "折叠列表", en: "Collapse lists" })}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="min-h-11 lg:hidden"
              aria-controls={mobilePane === "list" ? detailId : sidebarId}
              onClick={() => {
                const next = mobilePane === "list" ? "detail" : "list";
                // A router transition can commit the selected ID after the user already went back.
                if (next === "list" && !linkedDetail && detailKey != null) previousLink.current = String(detailKey);
                focusPane.current = next;
                setMobilePane(next);
              }}
            >
              {mobilePane === "list" ? <PanelLeftClose /> : <PanelLeftOpen />}
              {mobilePane === "list"
                ? tl({ zh: "查看详情", en: "View details" })
                : tl({ zh: "返回列表", en: "Back to list" })}
            </Button>
          </>
        }
      />
      {navigation && <div className="mb-3 min-w-0 shrink-0">{navigation}</div>}
      <div className={cn(
        "grid min-h-0 min-w-0 flex-1 grid-cols-[minmax(0,1fr)] gap-4",
        !collapsed && "lg:grid-cols-[clamp(16rem,25%,20rem)_minmax(0,1fr)]",
      )}>
        <aside
          id={sidebarId}
          ref={sidebarRef}
          data-master-sidebar
          aria-label={tl({ zh: "列表", en: "Lists" })}
          className={cn(
            "flex min-h-0 min-w-0 flex-col gap-3",
            collapsed && "lg:hidden",
            mobilePane === "detail" && "max-lg:hidden",
          )}
        >
          <SelectDetail.Provider value={openDetail}>{sidebar}</SelectDetail.Provider>
        </aside>
        <div
          id={detailId}
          ref={detail.viewport}
          onScroll={detail.onScroll}
          data-master-detail
          role="region"
          aria-label={tl({ zh: "详情", en: "Details" })}
          tabIndex={0}
          className={cn(
            "min-h-0 min-w-0 overflow-auto overscroll-contain focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring",
            mobilePane === "list" && "max-lg:hidden",
          )}
        >
          <div ref={detail.content} className="min-w-0">{children}</div>
        </div>
      </div>
    </div>
  );
}

/** Keep the filters and page controls outside the scrollable rows. */
export function MasterList({
  title,
  count,
  actions,
  toolbar,
  footer,
  children,
  listKey,
}: {
  title: ReactNode;
  count?: number;
  actions?: ReactNode;
  toolbar?: ReactNode;
  footer?: ReactNode;
  children: ReactNode;
  listKey: string;
}) {
  const titleId = useId();
  const list = usePaneScroll(listKey + ":scroll");

  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col gap-2">
      <header className="shrink-0 space-y-2">
        <div className="flex min-h-8 flex-wrap items-center justify-between gap-x-2 gap-y-1">
          <h2 id={titleId} className="flex min-w-0 flex-wrap items-center gap-1.5 text-sm font-semibold">
            {title}
            {typeof count === "number" && (
              <span className="text-xs font-normal text-muted-foreground">{count}</span>
            )}
          </h2>
          {actions && (
            <div className="flex max-w-full flex-wrap items-center gap-1.5">
              {actions}
            </div>
          )}
        </div>
        {toolbar}
      </header>
      <div
        ref={list.viewport}
        tabIndex={0}
        role="region"
        aria-labelledby={titleId}
        onScroll={list.onScroll}
        className="min-h-0 flex-auto overflow-auto overscroll-contain rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
      >
        <div className="space-y-2 p-0.5" ref={list.content}>{children}</div>
      </div>
      {footer && <div className="shrink-0">{footer}</div>}
    </section>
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
  const selectDetail = useContext(SelectDetail);
  return (
    <button
      type="button"
      onClick={onClick && ((event) => {
        onClick();
        selectDetail?.(event.currentTarget);
      })}
      aria-pressed={selected}
      className={cn(
        "block w-full min-w-0 rounded-md border border-border px-3 py-2 text-left transition-colors hover:bg-accent focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring",
        selected && "bg-accent",
        className,
      )}
    >
      {children}
    </button>
  );
}
