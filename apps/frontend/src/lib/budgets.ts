import { apiRequest } from "@/lib/api";
import type { Budget } from "@/lib/types";

/** Earliest year the budgets API accepts. There is no previous year to copy into it. */
export const MIN_BUDGET_YEAR = 2000;

export type BudgetCopyItem = Pick<Budget, "category_id" | "period_type" | "amount" | "currency"> & {
  status: "copy" | "skip";
};

export type BudgetCopyResponse = {
  year: number;
  source_year: number;
  items: BudgetCopyItem[];
};

/** List of one year, to be read with `fetchStablePages`. */
export function budgetsPath(year: number): string {
  return `/budgets?sort_by=position&sort_order=asc&year=${year}`;
}

export function budgetSpendPath(year: number): string {
  return `/budgets/spend?year=${year}`;
}

/** Budgets of the previous year that `year` would receive. Writes nothing. */
export function previewCopyPrevious(year: number): Promise<BudgetCopyResponse> {
  return requestCopyPrevious(year, true);
}

/** Copies them. Categories already budgeted in `year` are skipped, so repeating it is safe. */
export function confirmCopyPrevious(year: number): Promise<BudgetCopyResponse> {
  return requestCopyPrevious(year, false);
}

function requestCopyPrevious(year: number, dryRun: boolean): Promise<BudgetCopyResponse> {
  return apiRequest<BudgetCopyResponse>("/budgets/copy-previous", {
    method: "POST",
    body: JSON.stringify({ year, dry_run: dryRun }),
    // The preview only reads, and its dialog shows the failure with a retry.
    handlesFatalErrors: dryRun,
  });
}

export function formatBudgetCount(count: number): string {
  return count === 1 ? "1 presupuesto" : `${count} presupuestos`;
}
