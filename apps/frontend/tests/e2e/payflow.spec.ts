import { expect, test } from "@playwright/test";

import { loginWithDemo } from "./helpers";


test("should display monthly analytics and disable mutations when a transaction is tagged", async ({ page }) => {
  await loginWithDemo(page);

  await page.route("**/api/v1/insights/summary**", async (route) => {
    const monthKey = new URL(route.request().url()).searchParams.get("month_key");
    const payflow = monthKey === "2025-04"
      ? {
          gross_consumption: "80.00",
          full_net_cost: "60.00",
          savings: "20.00",
          savings_rate: "25.00",
          reimbursement: "7.00",
        }
      : monthKey === "2025-03"
        ? {
            gross_consumption: "0.00",
            full_net_cost: "0.00",
            savings: "0.00",
            savings_rate: null,
            reimbursement: "0.00",
          }
        : null;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        income: "60.00",
        expenses: "53.00",
        balance: "7.00",
        transaction_count: 3,
        top_categories: [],
        monthly_comparison: [
          { month_key: "2025-03", month_label: "mar 25", income: "6.00", expenses: "6.00", net: "0.00", transactions: 2 },
          { month_key: "2025-04", month_label: "abr 25", income: "60.00", expenses: "53.00", net: "7.00", transactions: 3 },
        ],
        account_balances: [],
        available_months: [
          { month_key: "2025-03", month_label: "marzo 2025" },
          { month_key: "2025-04", month_label: "abril 2025" },
        ],
        expense_categories: [],
        daily_pacing: [],
        savings_rate: 11.67,
        payflow,
      }),
    });
  });

  await page.goto("/app/insights");
  await expect(page.getByRole("heading", { name: "Ahorro con Payflow" })).toBeVisible();
  const card = page.getByRole("region", { name: "Ahorro con Payflow" });
  await expect(card).toContainText("80,00 €");
  await expect(card).toContainText("60,00 €");
  await expect(card).toContainText("20,00 €");
  await expect(card).toContainText("25,00%");
  await expect(card).toContainText("7,00 €");
  await expect(card).toContainText("no son ingresos, gastos, presupuestos, categorías ni transferencias");

  await page.getByRole("button", { name: "Mes anterior" }).click();
  await expect(page.getByRole("region", { name: "Ahorro con Payflow" })).toContainText("—");

  await page.route("**/api/v1/accounts?**", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ items: [{ id: "acc", name: "Payflow", type: "checking", currency: "EUR" }], total: 1, limit: 100, offset: 0 }),
  }));
  await page.route("**/api/v1/categories?**", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ items: [{ id: "cat", name: "Restaurantes", type: "expense", color: "#f97316", icon: "utensils" }], total: 1, limit: 100, offset: 0 }),
  }));
  let includeOrdinaryTransaction = true;
  await page.route("**/api/v1/transactions?**", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({
      items: [
        {
          id: "payflow-expense", account_id: "acc", category_id: "cat", date: "2025-04-08",
          amount: "-11.00", currency: "EUR", description: "Compra ficticia", notes: null,
          transfer_group_id: null, payflow_role: "expense", payflow_gross_amount: "30.00",
          payflow_full_net_amount: "18.00", payflow_savings_amount: "12.00",
          payflow_reimbursement_amount: "7.00", created_at: "2025-04-08T00:00:00Z", updated_at: "2025-04-08T00:00:00Z",
        },
        ...(includeOrdinaryTransaction ? [{
          id: "ordinary", account_id: "acc", category_id: "cat", date: "2025-04-11",
          amount: "-9.50", currency: "EUR", description: "Gasto ordinario", notes: null,
          transfer_group_id: null, payflow_role: null, payflow_gross_amount: null,
          payflow_full_net_amount: null, payflow_savings_amount: null,
          payflow_reimbursement_amount: null, created_at: "2025-04-11T00:00:00Z", updated_at: "2025-04-11T00:00:00Z",
        }] : []),
      ], total: includeOrdinaryTransaction ? 2 : 1, limit: 20, offset: 0,
    }),
  }));

  await page.goto("/app/transactions");
  const taggedRow = page.getByRole("row").filter({ hasText: "Compra ficticia" });
  await expect(taggedRow).toContainText("Payflow · solo lectura");
  await expect(taggedRow).toContainText("Bruto 30,00 €");
  await expect(taggedRow).toContainText("Neto Payflow 18,00 €");
  await expect(taggedRow).toContainText("Tu gasto 11,00 €");
  await expect(taggedRow).toContainText("Ahorro 12,00 €");
  await expect(taggedRow).toContainText("Reembolso 7,00 €");
  await expect(taggedRow.getByRole("checkbox")).toHaveCount(0);
  await expect(taggedRow.getByRole("button", { name: /Acciones de transacción/ })).toHaveCount(0);

  const ordinaryRow = page.getByRole("row").filter({ hasText: "Gasto ordinario" });
  await expect(ordinaryRow.getByRole("checkbox")).toHaveCount(1);
  await expect(ordinaryRow.getByRole("button", { name: /Acciones de transacción/ })).toHaveCount(1);

  includeOrdinaryTransaction = false;
  await page.reload();
  await expect(page.getByRole("checkbox", { name: "Seleccionar todas" })).toBeDisabled();
});
