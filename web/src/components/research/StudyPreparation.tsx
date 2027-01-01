import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useT } from "@/i18n";
import { Button } from "@/components/ui/button";
import { datasetApi, strategySpecApi } from "@/lib/research";
import type { Topic } from "@/lib/research-workspace";
import { dataHref } from "@/lib/data-links";
import { isPracticeStrategy, isStudyPrice, strategyStudioUrl, topicRunsUrl } from "@/lib/study-links";

const denied = (reason: unknown) => !!reason && typeof reason === "object" && "status" in reason
  && [401, 403].includes(Number(reason.status));

export default function StudyPreparation({ topic }: { topic: Topic }) {
  const { lang } = useT();
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const data = useQuery({
    queryKey: ["dataset-releases", "studio"], queryFn: () => datasetApi.releases({ limit: 50 }), retry: false,
  });
  const specs = useQuery({
    queryKey: ["spec-list", "run-setup"], queryFn: () => strategySpecApi.list(100, true), retry: false,
  });
  const prices = Array.isArray(data.data) && data.data.some(isStudyPrice);
  const options = Array.isArray(specs.data) && specs.data.some((s) => s.published && !isPracticeStrategy(s));
  const id = topic.topic_id;
  const links = [
    {
      label: t("行情", "Prices"),
      href: dataHref({ tab: "datasets", topic: id }),
      action: t("查找数据", "Find data"),
      query: data,
      ready: prices ? t("已有可用行情，仍需核对日期和基准。", "Prices found. Confirm dates and benchmark.")
        : t("近期未见可用的非样例行情。先查已有数据，再决定是否补齐。", "No recent non-sample prices found. Check coverage before requesting data."),
    },
    {
      label: t("策略", "Strategy"),
      href: strategyStudioUrl(id, topic.goal?.version),
      action: t("去选策略或新建", "Select or create a strategy"),
      query: specs,
      ready: options ? t("已有已发布版本，可在预检时选择。", "Published versions available for preflight.")
        : t("近期未见已发布的非练习策略。可从无代码模板开始，保存后还需发布。", "No recent published study strategies found. Choose a no-code template, save it, then publish."),
    },
  ];
  return (
    <section className="space-y-2 border-y py-3 text-sm" aria-label={t("研究准备", "Prepare a study")}>
      <h3 className="font-semibold">{t("下一步，核对数据和策略", "Next, check your data and strategy")}</h3>
      {links.map(({ label, query, ready, action, href }) => (
        <div key={label} className="grid items-center gap-x-3 sm:grid-cols-[5rem_1fr_auto]">
          <span className="font-medium">{label}</span>
          <span className="text-muted-foreground">
            {query.isPending ? t("正在检查…", "Checking…")
              : query.isError ? denied(query.error) ? t("当前权限无法查看。", "Access denied.")
                : t("暂时无法确认。", "Status unknown.") : ready}
            {query.isError && <Button variant="link" className="h-auto px-1 py-0" onClick={() => void query.refetch()}>{t("重新检查", "Recheck")}</Button>}
          </span>
          <Link to={href} className="inline-flex min-h-11 items-center text-primary underline sm:min-h-8">{action}</Link>
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-3">
        <Link className="inline-flex min-h-11 items-center text-primary underline sm:min-h-8"
          to={dataHref({ tab: "sync", topic: id })}>{t("查看缺口与补数预览", "Check gaps and preview backfill")}</Link>
        <Link className="inline-flex min-h-11 items-center text-primary underline sm:min-h-8"
          to={topicRunsUrl(id, undefined, topic.goal?.version) + "&configure=1"}>{t("进入本课题预检", "Open topic preflight")}</Link>
      </div>
    </section>
  );
}
