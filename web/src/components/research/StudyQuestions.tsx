import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { researchDocsApi } from "@/lib/research";
import type { Goal, TopicDraftInput } from "@/lib/research-workspace";

const templatePath = "study-questions.md";
const templates = [
  {
    title: { zh: "比较同期基准", en: "Compare a benchmark" },
    question: { zh: "扣除费用之后，这个策略在选定时期能否跑赢基准？", en: "Did the strategy beat its benchmark over the selected period after costs?" },
    criteria: { zh: "扣费后收益应高于同期基准，同时记录最大回撤。缺少基准、时期不一致或费用不清时不作判断。", en: "Require a positive difference after costs. Record maximum drawdown. Leave the answer open if benchmark, dates or fees cannot be confirmed." },
  },
  {
    title: { zh: "检查下跌风险", en: "Review drawdown" },
    question: { zh: "在这段时期，组合从先前高点最多下跌了多少？", en: "How far did the portfolio fall from a previous peak during this period?" },
    criteria: { zh: "记录逐日权益和最大回撤。只在预先约定上限且证据完整时判断是否达标。", en: "Record daily equity and maximum drawdown. Assess compliance only with complete evidence and a prespecified limit." },
  },
  {
    title: { zh: "核对费用影响", en: "Check fee impact" },
    question: { zh: "采用两组预先约定的费用，结果相差多少？", en: "How did results change under two prespecified fee assumptions?" },
    criteria: { zh: "仅改变约定费用，其余条件保持一致。记录实际费用与收益差。其他输入变化时不将差异归因于费用。", en: "Vary only the specified fees. Record costs and return differences. Do not attribute differences to fees if other inputs changed." },
  },
];

export function QuestionTemplates({ draft, choose }: { draft: TopicDraftInput; choose: (draft: TopicDraftInput) => void }) {
  const { tl } = useT();
  const locked = !!(draft.question || draft.title) && !templates.some((item) =>
    item.question.zh === draft.question && item.title.zh === draft.title
      || item.question.en === draft.question && item.title.en === draft.title);
  return (
    <section className="space-y-2" aria-label={tl({ zh: "问题模板", en: "Question templates" })}>
      <p className="text-sm">{tl({ zh: "先选一个问题，也可以直接写自己的想法。模板只填写下面两项。", en: "Choose a question or write your own. Templates only fill the two fields below." })}</p>
      <div className="flex flex-wrap gap-2">
        {templates.map((item) => (
          <Button key={item.title.en} type="button" variant="outline" disabled={locked}
            className="min-h-11 sm:min-h-9" onClick={() => choose({ ...draft, title: tl(item.title), question: tl(item.question) })}>
            {tl(item.title)}
          </Button>
        ))}
        {!locked && (draft.title || draft.question) &&
          <Button type="button" variant="ghost" onClick={() => choose({ ...draft, title: "", question: "" })}>
            {tl({ zh: "从空白开始", en: "Start blank" })}
          </Button>}
      </div>
    </section>
  );
}

export function GoalHelp({ question, goal, change }: { question: string; goal: Goal; change: (goal: Goal) => void }) {
  const { tl } = useT();
  const matched = templates.find((item) => item.question.zh === question || item.question.en === question);
  const docs = useQuery({ queryKey: ["research-docs"], queryFn: researchDocsApi.list, retry: false });
  const found = docs.isSuccess && docs.data.docs?.some((doc) => doc.path === templatePath);
  return (
    <div className="space-y-2 rounded-md bg-muted/50 px-3 py-2 text-sm leading-relaxed">
      <h4 className="font-medium">{tl({ zh: "怎样判断这次研究的结果？", en: "How will you judge the result?" })}</h4>
      <p>{tl({
        zh: "写下比较对象、衡量方式和证据不足的情况。第一次可用 v1，改变标准时请更新版本。目标来源要能说明这条标准。",
        en: "Name the comparison, measure and conditions for insufficient evidence. Start at v1 and change the version when criteria change. Select a source that supports those criteria.",
      })}</p>
      {matched && <p>{tl(matched.criteria)}</p>}
      {matched && found && (
        <div className="flex flex-wrap items-center gap-3">
          <Button type="button" variant="outline" className="min-h-11 sm:min-h-9" disabled={!!goal.criteria || !!goal.source.ref_id}
            onClick={() => change({ ...goal, criteria: tl(matched.criteria), source: { kind: "document", ref_id: templatePath } })}>
            {tl({ zh: "采用这条标准和来源", en: "Use these criteria and source" })}
          </Button>
          <Link className="text-primary underline" to={"/research/docs?doc=" + templatePath} target="_blank" rel="noopener">
            {tl({ zh: "阅读标准原文", en: "Read source" })}
          </Link>
        </div>
      )}
      {!docs.isPending && (!docs.data?.docs?.length || docs.isError) &&
        <p>{tl({ zh: "暂未取得文档目录。可以填写可核实的研究文档路径，或保留草稿稍后继续。", en: "Document list unavailable. Enter a verifiable document path or keep the draft for later." })}</p>}
    </div>
  );
}
