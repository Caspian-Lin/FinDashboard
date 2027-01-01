import { useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { LoadingState } from "@/components/ui/states";
import { useT } from "@/i18n";
import { guidance, jobFacts } from "@/lib/research-progress";
import { ApiError } from "@/lib/api";
import { previewStarterBundle, submitBundle, type BundlePreview } from "@/lib/release-bundle";
import { strategySpecApi } from "@/lib/research";
import { topicRunApi, workspaceApi } from "@/lib/research-workspace";
import reference from "@/lib/starter-reference.json";
import {
  exercise, exerciseDocument, exerciseRunning, loadExercise, matchesBundle, previewExercise,
  readExercise, rememberExercise, type ExercisePointers,
} from "@/lib/starter";
import { topicRunLink } from "@/lib/topic-navigation";
import { IMPORT_URL } from "./FirstResearch";

const { release, strategy, scope, capital } = reference;
const stages = {
  data: 0, importing: 0, importStopped: 0, missingJob: 0, differentData: 0,
  topic: 1, activate: 1, differentTopic: 1, missingTopic: 1, missingSource: 1,
  strategy: 2, publish: 2, differentStrategy: 2, preflight: 3, differentRun: 3, receipt: 4,
};

function ActionLink({ to, children }: { to: string; children: ReactNode }) {
  return <Link to={to} className="inline-flex min-h-11 items-center text-sm text-primary underline underline-offset-4 sm:min-h-9">{children}</Link>;
}

export default function StarterPractice() {
  const { lang } = useT();
  const t = (zh: string, en: string) => lang === "zh" ? zh : en;
  const labels = [t("数据", "Data"), t("问题", "Goal"), t("策略", "Strategy"), t("预检", "Review"), t("结果", "Report")];
  const qc = useQueryClient();
  const [ids, setIds] = useState(readExercise);
  const [bundle, setBundle] = useState<BundlePreview>();
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof previewExercise>>>();
  const locked = useRef(false);
  const state = useQuery({
    queryKey: ["starter", ids],
    queryFn: () => loadExercise(ids),
    retry: false,
    refetchInterval: (q) => {
      const item = q.state.data;
      if (q.state.error) return false;
      return item?.step === "importing" || (item?.step === "receipt" && exerciseRunning(item.run)) ? 2500 : false;
    },
  });
  const current = state.data;
  const move = (next: ExercisePointers) => {
    rememberExercise(next);
    setIds(next);
    setBundle(undefined);
    setPreview(undefined);
  };
  const action = useMutation({
    mutationFn: (fn: () => Promise<void>) => fn(),
    retry: false,
    onError: () => { setPreview(undefined); setBundle(undefined); },
    onSettled: async () => {
      await Promise.all(["starter", "topics", "topic", "topic-runs", "dataset-releases", "research-runs"]
        .map((key) => qc.invalidateQueries({ queryKey: [key] })));
      locked.current = false;
    },
  });

  const act = (label: string, fn: () => Promise<void>) => (
    <Button className="min-h-11 sm:min-h-9" disabled={action.isPending || state.isFetching}
      onClick={() => {
        if (locked.current) return;
        locked.current = true;
        action.mutate(fn);
      }}>
      {action.isPending ? t("正在核对…", "Checking…") : label}
    </Button>
  );

  const resetLink = (
    <Button variant="outline" className="min-h-11 sm:min-h-9" onClick={() => {
      action.reset();
      move({});
    }}>{t("清除本机练习链接", "Forget local exercise links")}</Button>
  );
  const topicPath = "/research/topics?" + new URLSearchParams(ids.topic ? { topic: ids.topic, section: "runs" } : {});
  const openData = <ActionLink to={IMPORT_URL}>{t("去数据页核对", "Check the data page")}</ActionLink>;
  const id = ids.topic;
  const error = state.error ?? action.error;
  const status = error instanceof ApiError ? error.status : undefined;
  const stage = current ? stages[current.step] : 0;
  const unavailable = status === 401 || status === 403;
  const recover = () => {
    action.reset();
    setPreview(undefined);
    setBundle(undefined);
    void state.refetch();
  };

  function stepContent() {
    if (state.isError || action.isError) return (
      <>
        <div className="space-y-2" role="alert">
          <h2 className="text-lg font-semibold">{unavailable
            ? t("当前没有完成这一步的权限", "Permission is required for this step")
            : status === 409 ? t("输入或版本有变化，请重新预览", "Inputs or versions changed. Preview again.")
              : t("暂时无法确认这一步", "This step could not be confirmed")}</h2>
          <p>{unavailable ? t("仍可查看只读样例，或联系工作台管理者核对权限。", "You can read the sample or contact the workspace operator.")
            : t("先检查原任务和已保存的记录。重新核对只读取状态，不会重复提交。", "Check the original job and saved records first. Rechecking reads state without resubmitting.")}</p>
          <details><summary className="cursor-pointer py-2">{t("诊断信息", "Diagnostics")}</summary>
            <code className="break-all">{status} {error?.message}</code>
          </details>
        </div>
        <div className="flex flex-wrap gap-3">
          <Button variant="outline" onClick={recover} disabled={state.isFetching}>{t("重新核对", "Recheck")}</Button>
          <ActionLink to="/jobs">{t("查看已有任务", "Check existing jobs")}</ActionLink>
        </div>
      </>
    );
    if (!current) return <LoadingState rows={3} />;

    switch (current.step) {
      case "data":
        return (
          <>
            <h2 className="text-lg font-semibold">{t("先准备合成行情", "Prepare synthetic prices")}</h2>
            {!current.available ? (
              <>
                <p>{t("此版本没有随包数据。可以在数据页导入同版合成包，或返回只读样例。", "This build has no sample bundle. Import the matching version from the data page or return to the read-only sample.")}</p>
                {openData}
              </>
            ) : !bundle ? (
              <>
                <p>{t("只在本机检查样例包。预览不会导入数据，不需要开通行情服务。", "Inspect the bundled data locally. Previewing imports nothing and needs no data subscription.")}</p>
                {act(t("预览样例包", "Preview sample bundle"), async () => setBundle(await previewStarterBundle()))}
              </>
            ) : (
              <>
                {matchesBundle(bundle) ? (
                  <>
                    <p>{t("将添加一份冻结数据发布及配套交易日历。不会覆盖已有发布。", "Import one frozen release and its trading calendar. Existing releases will be preserved.")}</p>
                    <p>{release.start_date} – {release.end_date} · {release.symbol_count} {t("个标的，含一个仅供比较的指数", "instruments, including one benchmark only")}</p>
                    <code className="block break-all text-xs">{release.release_id} · {release.release_checksum}</code>
                    {act(t("确认导入", "Confirm import"), async () => {
                      const job = await submitBundle(bundle);
                      move({ ...ids, job: job.job_id });
                    })}
                  </>
                ) : (
                  <>
                    <p role="alert">{t("数据包版本或日历存在冲突，已停止导入。", "A bundle version or calendar conflict prevents import.")}</p>
                    {openData}
                  </>
                )}
              </>
            )}
          </>
        );
      case "importing":
      case "importStopped":
        return (
          <>
            <h2 className="text-lg font-semibold">{current.step === "importing"
              ? t("正在导入，离开后可继续", "Import in progress. You can come back later.")
              : t("尚未核实导入结果", "Import not verified")}</h2>
            <p>{guidance(jobFacts(current.job), lang).hint}</p>
            <details><summary className="cursor-pointer py-2">{t("任务详情", "Job details")}</summary>
              <p className="break-all">{current.job.job_id} · {current.job.status} {current.job.error_summary}</p>
            </details>
            <ActionLink to={"/jobs?job=" + encodeURIComponent(current.job.job_id)}>{t("查看原任务", "View original job")}</ActionLink>
            {current.step === "importStopped" && <div>{resetLink}</div>}
          </>
        );
      case "differentData":
        return <><p>{t("同名数据与本练习的版本或质量要求不一致，不能替换。", "Registered data differs in version or quality. It will not be replaced.")}</p>{openData}</>;
      case "missingTopic":
      case "missingJob":
      case "differentTopic":
      case "differentRun":
        return (
          <>
            <h2 className="text-lg font-semibold">{t("原记录已变化或无法核实", "The original record changed or could not be verified")}</h2>
            <p>{t("请检查已有课题与任务。清除链接只重置本浏览器的练习入口，保留所有研究数据。", "Review your topics and jobs. Forgetting links only resets this browser’s shortcut and keeps all research data.")}</p>
            {resetLink}
          </>
        );
      case "topic":
      case "activate": {
        const copy = exercise[current.step === "activate" ? current.lang : lang];
        const { title, question, criteria } = copy;
        return (
          <>
            <p className="text-muted-foreground">{t("已核对并复用样例数据", "Sample verified and ready")} · {release.release_id}</p>
            <h2 className="text-lg font-semibold">{question}</h2>
            <p>{t("判断标准", "Criteria")} · {criteria}</p>
            {current.step === "topic" ? (
              <>
                <p>{t("先将问题保存为练习草稿，下一步核对目标来源。", "Save the question as a draft, then verify its goal source.")}</p>
                {act(t("保存练习草稿", "Save exercise draft"), async () => {
                  const topic = await workspaceApi.createDraft({ title, question }, "starter-exercise-v1-" + lang);
                  move({ topic: topic.topic_id });
                })}
              </>
            ) : (
              <>
                <p>{t("已保存草稿。激活目标 v1 后可以准备策略，不会启动运行。", "Draft saved. Activate goal v1 to prepare a strategy. This starts no run.")}</p>
                <div className="flex flex-wrap gap-4">
                  {act(t("激活练习目标", "Activate exercise goal"), async () => {
                    await workspaceApi.activate(current.topic.topic_id, {
                      goal: { version: "v1", criteria, source: { kind: "document", ref_id: exerciseDocument } },
                    }, current.topic.revision);
                  })}
                  <ActionLink to={"/research/docs?doc=" + exerciseDocument}>{t("查看目标来源", "Read goal source")}</ActionLink>
                </div>
              </>
            )}
          </>
        );
      }
      case "missingSource":
        return <p role="alert">{t("缺少入门练习文档，无法核实目标。请检查研究文档后重试。", "The exercise document is missing. Check the research documents before activation.")}</p>;
      case "differentStrategy":
        return (
          <>
            <p role="alert">{t("同名策略 v1 与样例内容或状态不同。不会覆盖或发布已有版本。", "Version 1 differs in content or state. No existing version will be changed or published.")}</p>
            <ActionLink to="/research/strategy">{t("核对策略版本", "Check strategy versions")}</ActionLink>
          </>
        );
      case "strategy":
      case "publish":
        return (
          <>
            <h2 className="text-lg font-semibold">{t("用动量和低波动给候选打分", "Score candidates by momentum and low volatility")}</h2>
            <p>{t("动量占 80%，低波动占 20%。按综合分选择候选、等权分配。只使用这份合成行情。", "Combine 80% momentum with 20% low volatility. Select by score and weight equally, using only these synthetic prices.")}</p>
            <p className="break-all font-mono text-xs">{strategy.strategy_id} v1</p>
            {current.step === "strategy" ? (
              <>
                <p>{t("保存无代码规格后，还需单独发布才能使用。", "Save this no-code specification, then publish the version separately.")}</p>
                {act(t("保存策略草稿", "Save strategy draft"), async () => { await strategySpecApi.createDraft(strategy); })}
              </>
            ) : (
              <>
                <p>{t("已核对策略草稿。发布会固定这个版本，不会自动运行。", "Draft verified. Publishing fixes this version and starts no run.")}</p>
                {act(t("发布策略 v1", "Publish strategy v1"), async () => { await strategySpecApi.publish(strategy.strategy_id, 1, 1); })}
              </>
            )}
          </>
        );
      case "preflight":
        return (
          <>
            <h2 className="text-lg font-semibold">{t("核对这次研究的范围", "Review this research run")}</h2>
            <dl className="grid gap-2 sm:grid-cols-[auto_1fr]">
              <dt>{t("已发布策略", "Published strategy")}</dt><dd>{strategy.strategy_id} v1</dd>
              <dt>{t("决策期", "Decisions")}</dt><dd>{scope.decision.start} – {scope.decision.end} · {t("每周一次", "Weekly")}</dd>
              <dt>{t("前后窗口", "Additional sessions")}</dt><dd>{t("100 个交易日预热，1 个交易日用于期末估值", "100 warm-up sessions and one for final valuation")}</dd>
              <dt>{t("固定候选", "Fixed candidates")}</dt><dd>{scope.universe.explicit_symbols.join(", ")}</dd>
              <dt>{t("仅作基准", "Benchmark only")}</dt><dd>{scope.benchmarks[0]}</dd>
              <dt>{t("初始资金", "Initial capital")}</dt><dd>¥{capital.toLocaleString("en-US")}</dd>
              <dt>{t("费用政策", "Fee policy")}</dt><dd>{reference.fee_policy_version}</dd>
            </dl>
            {!preview ? (
              <>
                <p>{t("先检查数据覆盖和组合输入。通过后需要再次确认才会运行。", "Check data coverage and portfolio inputs first. A separate confirmation starts the run.")}</p>
                {act(t("预检研究输入", "Preview run inputs"), async () => setPreview(await previewExercise(current.topicId, current.checksum)))}
              </>
            ) : (
              <>
                <p>{t("预检通过。只会启动一次合成数据研究，不会下单。", "Checks passed. This starts a single synthetic research run and places no live orders.")}</p>
                {preview.warnings.length > 0 && <p className="break-words">{t("数据提示", "Data warnings")} · {JSON.stringify(preview.warnings)}</p>}
                <details>
                  <summary className="cursor-pointer py-2">{t("预检凭据", "Preview references")}</summary>
                  <p className="break-all font-mono text-xs">{preview.input.data_scope_resolution_id}<br />{preview.input.expected_manifest_checksum}</p>
                </details>
                {act(t("确认运行一次", "Confirm one run"), async () => {
                  const receipt = await topicRunApi.start(current.topicId, preview.input);
                  move({ topic: current.topicId, run: receipt.run_id });
                })}
              </>
            )}
          </>
        );
      case "receipt": {
        const { run } = current;
        const ready = run.run_status === "completed";
        const status = guidance({ state: run.state, job: run.job_status, run: run.run_status, attempt: run.job_attempt, limit: run.job_max_attempts, code: run.error_code }, lang);
        return (
          <>
            <h2 className="text-lg font-semibold">{ready ? t("你的练习报告已生成", "Your exercise report is ready")
              : exerciseRunning(run) ? t("已接收研究任务，可以稍后回来", "Your run was accepted. You may return later.")
                : t("研究未完成，请检查原任务", "Run incomplete. Review the original job.")}</h2>
            <p>{status.hint}</p>
            <details><summary className="cursor-pointer py-2">{t("运行详情", "Run details")}</summary>
              <p className="break-words">{run.run_id} · {run.state} {run.error_summary}</p>
            </details>
            <div className="flex flex-wrap gap-4">
              <Button asChild className="min-h-11 sm:min-h-9">
                <Link to={topicRunLink(run.topic_id, run.run_id, ready)}>{ready
                  ? t("打开我的报告", "Open my report") : t("跟踪原运行", "Track original run")}</Link>
              </Button>
              {run.job_id && <ActionLink to={"/jobs?job=" + encodeURIComponent(run.job_id)}>{t("查看原任务", "View original job")}</ActionLink>}
            </div>
          </>
        );
      }
    }
  }

  return (
    <article className="max-w-4xl space-y-5 text-sm leading-relaxed [overflow-wrap:anywhere]">
      <PageHeader title={t("用合成数据完成第一次研究", "Your first study with synthetic data")} />
      <ol className="flex flex-wrap gap-y-2" aria-label={t("练习进度", "Exercise progress")}>
        {labels.map((label, i) => (
          <li key={i} aria-current={i === stage ? "step" : undefined}
            className={"min-w-14 flex-1 border-t-2 pt-2 text-xs sm:text-sm " + (i <= stage ? "border-primary font-medium text-primary" : "text-muted-foreground")}>
            {i < stage ? <Check aria-hidden className="mr-1 inline size-3" /> : (i + 1) + " "}{label}
          </li>
        ))}
      </ol>
      <section className="space-y-4 rounded-lg border bg-card p-4 sm:p-6" aria-live="polite" aria-busy={action.isPending}>
        {stepContent()}
      </section>
      <div className="flex flex-wrap items-center gap-x-5">
        {id && <ActionLink to={topicPath}>{t("查看练习课题", "Review exercise topic")}</ActionLink>}
        <ActionLink to="/research/topics?new=1">{t("单独研究自己的问题", "Start a separate study")}</ActionLink>
        {!error && <Button variant="ghost" disabled={action.isPending || state.isFetching} onClick={recover}>{t("重新核对进度", "Recheck progress")}</Button>}
      </div>
    </article>
  );
}
