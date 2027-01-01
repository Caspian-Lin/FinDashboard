import type { ReactNode } from "react";
import { Table } from "@/components/ui/table";
import { formatCurrency } from "@/lib/utils";
import "./period-comparison.css";

interface BalanceRow {
  budget: number;
  heading?: ReactNode;
  /** A shortfall message replaces all numeric cells when one lot is unaffordable. */
  values: ReactNode[] | string;
}

interface Props {
  label: string;
  columns: string[];
  rows: BalanceRow[];
  current?: number;
}

/** Share the period report's narrow-pane layout while keeping native table headings. */
export function CapitalTable({ label, columns, rows, current }: Props) {
  const [first, ...metrics] = columns;
  return <div className="same-period-panel">
    <Table className="same-period-table capital-table text-right text-xs tabular-nums" aria-label={label}>
      <thead className="bg-muted"><tr>
        <th scope="col" className="text-left font-medium">{first}</th>
        {metrics.map(title => <th scope="col" key={title} className="font-medium">{title}</th>)}
      </tr></thead>
      <tbody>{rows.map(({ budget, heading, values }) =>
        <tr key={budget} className={budget === current ? "border-b bg-accent font-semibold" : "border-b"}>
          <th scope="row" className="text-left font-medium">
            <span aria-hidden="true" className="same-period-label text-muted-foreground">{first}</span>
            {heading ?? "¥" + formatCurrency(budget, 0)}
          </th>
          {typeof values === "string" ? <td className="text-left" colSpan={metrics.length}>{values}</td>
            : values.map((value, i) => <td key={metrics[i]}>
              <span aria-hidden="true" className="same-period-label text-muted-foreground">{metrics[i]}</span>
              {value}
            </td>)}
        </tr>)}</tbody>
    </Table>
  </div>;
}
