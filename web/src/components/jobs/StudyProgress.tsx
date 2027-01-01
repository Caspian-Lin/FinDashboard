import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useT } from "@/i18n";
import { Button } from "@/components/ui/button";
import type { JobOut } from "@/lib/api";
import { experimentApi } from "@/lib/research";
import { guidance, jobFacts, type ProgressFacts } from "@/lib/research-progress";

interface Props {
  facts: ProgressFacts;
  checked?: number;
  refresh?: () => void;
  compact?: boolean;
}

export function StudyProgress({ facts, checked, refresh, compact }: Props) {
  const { lang, tl } = useT();
  const info = guidance(facts, lang);
  return (
    <div className={compact ? "mt-2 text-sm" : "space-y-1 border-l-2 border-primary pl-3 text-sm"}>
      <p className="font-medium">{info.title}</p>
      <p className="text-muted-foreground">{info.hint}</p>
      {facts.unavailable && checked !== undefined && checked > 0 && (
        <p className="text-xs text-muted-foreground">
          {tl({ zh: "上次确认", en: "Last confirmed" })} · {new Date(checked).toLocaleString(lang === "zh" ? "zh-CN" : "en-US")}
        </p>
      )}
      {facts.unavailable && refresh && (
        <Button variant="outline" className="mt-2 min-h-11 sm:min-h-9" onClick={refresh}>
          {tl({ zh: "重新连接并查询", en: "Reconnect and check" })}
        </Button>
      )}
    </div>
  );
}

export function ValidationJobHelp({ job }: { job: JobOut }) {
  const { tl } = useT();
  const id = job.payload.experiment_id;
  const original = typeof id === "string" && /^[\w-]{1,128}$/.test(id) ? id : "";
  const experiment = useQuery({
    queryKey: ["validation-experiments", "detail", original],
    queryFn: () => experimentApi.get(original),
    enabled: !!original, retry: false,
    refetchInterval: ({ state }) => state.data?.final_test_unsealed || !["running", "queued", "retry_waiting"].includes(job.status)
      ? false : 5000,
  });
  const verified = !!original && experiment.data?.experiment_id === original;
  return (
    <div className="space-y-1">
      <StudyProgress facts={{ ...jobFacts(job), finalUsed: verified && experiment.data?.final_test_unsealed }} />
      {(!verified || experiment.isError) && <p className="text-sm text-muted-foreground">
        {tl({ zh: "先核实原实验的揭盲状态，不能根据任务失败推断窗口可用。", en: "Check the original experiment. A failed job does not imply a reusable final window." })}
      </p>}
      {original && <Link to={"/research/experiments?" + new URLSearchParams({ experiment: original })} className="inline-flex min-h-11 items-center text-sm text-primary underline">
        {tl({ zh: "检查原实验及揭盲记录", en: "Inspect original experiment and holdout" })}
      </Link>}
    </div>
  );
}
