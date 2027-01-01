import { Link } from "react-router-dom";
import { dataHref } from "@/lib/data-links";
import { useText } from "./opportunity-labels";

export function OpportunitySources({ releases, checksums, follow, followChecksums, origin }: {
  releases: string[]; checksums?: string[]; follow?: string[]; followChecksums?: string[];
  origin: { opportunity: string; budget?: number; account?: string };
}) {
  const t = useText();
  const sources = [
    ["bars", t("未复权日线", "Unadjusted bars")],
    ["daily_metrics", t("每日指标", "Daily metrics")],
    ["equity_execution_daily", t("交易限制", "Trading constraints")],
    ["corporate_actions", t("分红送转", "Corporate actions")],
  ];
  const list = (ids: string[], hashes?: string[]) => <ul className="space-y-1">
    {ids.map((id, i) => sources[i] && <li key={i} className="min-w-0 leading-5">
      <Link className="inline-block max-w-full break-all py-1 text-primary underline underline-offset-4"
        to={dataHref({ tab: "datasets", dataset: sources[i][0], release: id })} state={origin}>
        {sources[i][1]} · {id}
      </Link>
      {hashes?.[i] && <div className="break-all font-mono text-[11px] text-muted-foreground">SHA-256 {hashes[i]}</div>}
    </li>)}
  </ul>;
  return <details className="min-w-0 text-xs">
    <summary className="cursor-pointer py-2 text-primary">{t("本次使用的数据发布", "Releases used in this scan")}</summary>
    {list(releases, checksums)}
    {!!follow?.length && <>
      <div className="mt-2 font-medium">{t("后续行情发布", "Follow-up releases")}</div>
      {list(follow, followChecksums)}
    </>}
  </details>;
}
