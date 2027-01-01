import { Button } from "@/components/ui/button";
import { useText } from "./opportunity-labels";

export function OpportunityBudgets({ value, choose }: { value: string; choose: (budget: string) => void }) {
  const t = useText();
  return <div className="flex flex-wrap items-center gap-1 text-xs" role="group" aria-label={t("常用本金", "Budget presets")}>
    <span className="mr-1 text-muted-foreground">{t("常用本金", "Budget presets")}</span>
    {[5000, 10000, 50000, 100000, 200000].map(budget => <Button
      key={budget} type="button" size="sm" variant={Number(value) === budget ? "secondary" : "ghost"}
      className="min-h-11 min-w-11 px-2 tabular-nums sm:min-h-8" aria-pressed={Number(value) === budget}
      onClick={() => choose(String(budget))}>
      {budget === 5000 ? "¥5,000" : t("¥" + budget / 10000 + "万", "¥" + budget / 1000 + "k")}
    </Button>)}
  </div>;
}
