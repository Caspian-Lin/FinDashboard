import { Link, useSearchParams } from "react-router-dom";
import { useT } from "@/i18n";
import { cn } from "@/lib/utils";
import { sections, type Section } from "@/lib/topic-navigation";

export function TopicNavigation({ selected }: { selected: Section }) {
  const { tl } = useT();
  const [params] = useSearchParams();
  return (
    <nav className="sticky top-0 z-10 grid grid-cols-3 gap-0.5 min-[375px]:grid-cols-6 border-b bg-background py-1 text-sm sm:flex sm:flex-wrap sm:gap-2"
      aria-label={tl({ zh: "课题内容", en: "Topic sections" })}>
      {sections.map(([section, zh, en]) => {
        const next = new URLSearchParams(params);
        if (section === "all") next.delete("section");
        else next.set("section", section);
        return (
          <Link key={section} to={{ search: next.toString() }} aria-current={selected === section ? "page" : undefined}
            className={cn(
              "flex min-h-11 items-center justify-center rounded-md px-1 text-xs font-medium transition-colors hover:bg-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring sm:min-h-9 sm:px-3 sm:text-sm",
              selected === section ? "bg-accent text-primary" : "text-muted-foreground",
            )}>
            {tl({ zh, en })}
          </Link>
        );
      })}
    </nav>
  );
}
