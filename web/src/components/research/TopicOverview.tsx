import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { StatusBadge } from "@/components/ui/status-badge";
import { useT } from "@/i18n";
import type { Topic } from "@/lib/research-workspace";

export default function TopicOverview({ topics }: { topics: Topic[] }) {
  const { tl, lang } = useT();
  const states: Record<string, string> = lang === "zh"
    ? { draft: "草稿", active: "研究中", paused: "已暂停", closed: "已收束" } : {};

  return (
    <section aria-labelledby="recent-topics" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="recent-topics" className="font-semibold">{tl({ zh: "继续研究课题", en: "Continue a research topic" })}</h2>
        <Button variant="outline" className="min-h-11 sm:min-h-9" asChild>
          <Link to="/research/topics">{tl({ zh: "打开课题", en: "Open topics" })}</Link>
        </Button>
      </div>
      {!!topics.length && (
        <ul className="divide-y rounded-lg border bg-card">
          {topics.slice(0, 5).map((topic) => (
            <li key={topic.topic_id} className="space-y-1 px-4 py-3">
              <div className="flex flex-wrap items-center gap-2">
                <Link
                  className="flex min-h-11 items-center break-words text-sm font-semibold hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring sm:min-h-8"
                  to={`/research/topics?topic=${encodeURIComponent(topic.topic_id)}`}
                >
                  {topic.title}
                </Link>
                <StatusBadge status={topic.status} className="font-sans normal-case">{states[topic.status] ?? topic.status}</StatusBadge>
                {topic.updated_at && Number.isFinite(Date.parse(topic.updated_at)) &&
                  <time dateTime={topic.updated_at} className="text-xs text-muted-foreground">
                    {tl({ zh: "更新于 ", en: "Updated " })}{new Date(topic.updated_at).toLocaleDateString(lang === "zh" ? "zh-CN" : "en-US")}
                  </time>}
              </div>
              <p className="max-w-prose break-words text-sm text-muted-foreground">{topic.question}</p>
              {topic.next_step && (
                <p className="max-w-prose break-words text-sm">
                  <span className="font-medium">{tl({ zh: "下一步", en: "Next step" })} · </span>{topic.next_step}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
