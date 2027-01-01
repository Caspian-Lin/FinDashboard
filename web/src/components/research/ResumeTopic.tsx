import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { readShortcut, saveShortcut } from "@/lib/study-preferences";
import { guidance } from "@/lib/research-progress";
import { topicRunLink } from "@/lib/topic-navigation";
import { topicRunApi, workspaceApi, type Topic } from "@/lib/research-workspace";

function NextStep({ topic }: { topic: Topic }) {
  const { lang } = useT();
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const id = topic.topic_id;
  const exercise = topic.goal?.source?.ref_id === "starter-exercise.md";
  const activity = useQuery({
    queryKey: ["resume-run", id, topic.goal?.version],
    queryFn: () => topicRunApi.list(id, 1), retry: false,
    enabled: topic.status === "active", refetchOnMount: "always", gcTime: 0,
    refetchInterval: (query) => {
      const row = query.state.data?.items?.[0];
      return row && ["running", "queued", "retry_waiting", "cancel_requested"].includes(row.job_status ?? row.state) ? 5000 : false;
    },
  });
  const latest = activity.isSuccess && activity.data.items?.[0];
  const run = latest && latest.topic_id === id && latest.goal_version === topic.goal?.version
    && /^RR-[\w-]+$/.test(latest.run_id) && (!latest.job_id || /^BJ-[\w-]+$/.test(latest.job_id)) ? latest : null;
  const progress = run && guidance({
    state: run.state, job: run.job_status, run: run.run_status, code: run.error_code,
    attempt: run.job_attempt, limit: run.job_max_attempts,
  }, lang);
  const to = "/research/topics?topic=" + encodeURIComponent(id);
  let label = t("回到课题", "Resume topic");
  let href = to;
  let hint = topic.next_step;
  if (topic.status === "draft") {
    label = t("继续填写草稿", "Continue draft");
    hint = t("请先核对问题、判断标准和来源。", "Check the question, criteria and source.");
  } else if (topic.status === "closed" || topic.status === "paused") {
    label = t("复核原记录", "Review records");
    hint = topic.status === "closed" ? t("已收束，可查看结论与证据。", "Closed. Review conclusions and evidence.")
      : t("已暂停，请核对最近记录。", "Paused. Review the latest entry.");
  } else if (activity.isLoading || (!activity.isError && !activity.isFetchedAfterMount)) {
    hint = t("正在核对最近一次运行…", "Checking the latest run…");
  } else if (activity.isError) {
    hint = t("暂时无法核对运行状态。请打开原课题检查。", "Run status is unknown. Check the source topic.");
  } else if (latest && !run) {
    hint = t("最近的记录和当前目标不匹配。请回课题核对。", "The last record does not match the current goal. Check the topic.");
  } else if (run?.run_status === "completed" && progress?.finished) {
    href = topicRunLink(id, run.run_id, true);
    label = exercise ? t("打开上次练习报告", "Open last practice report") : t("打开上次报告", "Open last report");
    hint = exercise ? t("这是你在本机用合成数据完成的练习。", "This is your own local exercise using synthetic data.")
      : t("上次运行已完成，可以核对表现与证据。", "The last run finished. Check its performance and evidence.");
  } else if (run) {
    href = run.job_id ? "/jobs?" + new URLSearchParams({ job: run.job_id, topic: id }) : topicRunLink(id, run.run_id);
    label = run.job_id ? t("查看原任务", "Open original job") : t("查看原运行", "View original run");
    hint = progress ? progress.title + " · " + progress.hint : topic.next_step;
  } else if (exercise) {
    label = t("打开练习课题", "Open exercise topic");
    hint = t("使用的是合成数据。请在练习课题中核对进度。", "This topic uses synthetic data. Check its progress in the original topic.");
  }
  return (
    <>
      <p className="max-w-prose text-sm text-muted-foreground">{hint || t("查看数据和策略是否准备好。", "Check data and strategy readiness.")}</p>
      <Button asChild className="mt-2 min-h-11 sm:min-h-9">
        <Link to={href}>{label}<ArrowRight aria-hidden className="ml-1 size-4" /></Link>
      </Button>
    </>
  );
}

export default function ResumeTopic({ mark }: { mark: (id: string | null) => void }) {
  const { lang } = useT();
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const [pinned, setPinned] = useState(() => readShortcut("pinned"));
  const [recent, setRecent] = useState(() => readShortcut("recent"));
  const [failed, setFailed] = useState(false);
  const id = pinned ?? recent;
  const topic = useQuery({
    queryKey: ["topic", id], enabled: !!id, queryFn: () => workspaceApi.topic(id!), retry: false,
    refetchOnMount: "always",
  });
  const verified = topic.isSuccess && topic.data?.topic_id === id && topic.isFetchedAfterMount;
  useEffect(() => { mark(verified ? id : null); }, [mark, verified, id]);
  if (!id) return failed ? <p role="status">{t("未能保存偏好。", "Preference not saved.")}</p> : null;
  if (topic.isLoading || (!topic.isError && !topic.isFetchedAfterMount)) return <p role="status">{t("正在核对课题…", "Checking your topic…")}</p>;
  if (topic.isError || topic.data?.topic_id !== id) {
    return (
      <section className="flex flex-wrap items-center gap-3 rounded-md border p-3 text-sm">
        <p>{t("无法核对首页快捷入口对应的课题。", "This Home shortcut could not be verified.")}</p>
        <Button variant="outline" onClick={() => void topic.refetch()}>{t("重新核对课题", "Recheck topic")}</Button>
        <Button variant="ghost" onClick={() => {
          let ok = true;
          if (pinned === id) { ok = saveShortcut("pinned", null); setPinned(null); }
          if (recent === id) { ok = saveShortcut("recent", null) && ok; setRecent(null); }
          setFailed(!ok);
        }}>{t("移除快捷入口", "Remove shortcut")}</Button>
        {failed && <span>{t("未能保存偏好。", "Preference not saved.")}</span>}
      </section>
    );
  }
  const item = topic.data;
  const modified = item.updated_at || item.created_at;
  return (
    <section aria-labelledby="resume-label" className="space-y-2 rounded-lg border bg-card p-4 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-baseline gap-2 text-sm">
        <h2 id="resume-label" className="font-medium text-primary">{pinned ? t("置顶课题", "Pinned topic") : t("上次打开", "Last opened")}</h2>
        {modified && Number.isFinite(Date.parse(modified)) && <time dateTime={modified} className="text-muted-foreground">
          {t("更新于 ", "Updated ")}{new Date(modified).toLocaleString(lang === "zh" ? "zh-CN" : "en-US")}
        </time>}
      </div>
      <Link className="block text-lg font-semibold hover:underline" to={"/research/topics?topic=" + encodeURIComponent(item.topic_id)}>
        {item.title}
      </Link>
      <NextStep key={item.topic_id} topic={item} />
    </section>
  );
}
