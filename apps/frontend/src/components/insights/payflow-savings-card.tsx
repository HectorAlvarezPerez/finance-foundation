import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { formatCurrency } from "@/lib/format";
import type { PayflowMonthlyInsight } from "@/lib/types";

type PayflowSavingsCardProps = {
  insight: PayflowMonthlyInsight;
  currency: string;
  locale: string;
};

export function PayflowSavingsCard({ insight, currency, locale }: PayflowSavingsCardProps) {
  const metrics = [
    ["Consumo bruto", insight.gross_consumption],
    ["Coste neto Payflow", insight.full_net_cost],
    ["Ahorro", insight.savings],
    ["Reembolso", insight.reimbursement],
  ] as const;

  return (
    <section role="region" aria-labelledby="payflow-savings-title">
      <Card className="animate-slideUp">
        <CardHeader>
          <CardTitle>
            <span id="payflow-savings-title">Ahorro con Payflow</span>
          </CardTitle>
          <CardDescription>
            Datos analíticos: no son ingresos, gastos, presupuestos, categorías ni transferencias.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <dl className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
            {metrics.map(([label, value]) => (
              <div
                key={label}
                className="rounded-2xl border border-[var(--app-border)] bg-[var(--app-panel-strong)] px-4 py-3"
              >
                <dt className="text-xs font-medium text-[var(--app-muted)]">{label}</dt>
                <dd className="mt-1 text-lg font-bold text-[var(--app-ink)]">
                  {formatCurrency(Number(value), currency, locale)}
                </dd>
              </div>
            ))}
            <div className="rounded-2xl border border-[var(--app-border)] bg-[var(--app-panel-strong)] px-4 py-3">
              <dt className="text-xs font-medium text-[var(--app-muted)]">Tasa de ahorro</dt>
              <dd className="mt-1 text-lg font-bold text-[var(--app-ink)]">
                {insight.savings_rate === null
                  ? "—"
                  : `${Number(insight.savings_rate).toLocaleString(locale, {
                      minimumFractionDigits: 2,
                      maximumFractionDigits: 2,
                    })}%`}
              </dd>
            </div>
          </dl>
        </CardContent>
      </Card>
    </section>
  );
}
