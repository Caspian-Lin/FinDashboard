import type { ComponentProps } from "react";
import { Link } from "react-router-dom";
import { useT } from "@/i18n";
import { useReviewState } from "@/lib/data-navigation";

/** Keep the originating review only when moving between data views. */
export function DataLink(props: ComponentProps<typeof Link>) {
  const review = useReviewState();
  const { to } = props;
  const local = typeof to === "string"
    ? to === "/data" || to.startsWith("/data?")
    : to.pathname == null || to.pathname === "/data";
  return <Link state={local ? review : null} {...props} />;
}

export function ReviewLink() {
  const { tl } = useT();
  const review = useReviewState();
  if (!review) return null;
  return <Link to={review.opportunity} state={{ budget: review.budget, account: review.account }}
    className="inline-flex min-h-10 items-center text-sm text-primary underline underline-offset-4">
    {tl({ zh: "返回原复盘", en: "Return to original review" })}
  </Link>;
}
