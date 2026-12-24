import { expect, Page, Route, test } from "@playwright/test";

type DashboardMock = {
  accounts: Array<{
    id: string;
    name: string;
    type: string;
    currency: string;
  }>;
  accountBalances: Array<{
    account_id: string;
    name: string;
    total: string;
  }>;
  netWorth: {
    currency: string | null;
    accounts_value: string;
    investments_value: string;
    net_worth: string;
  };
};

async function fulfillJson(route: Route, body: unknown) {
  await route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

async function mockDashboard(page: Page, data: DashboardMock) {
  await page.route("**/api/v1/auth/me", (route) =>
    fulfillJson(route, {
      id: "user-1",
      name: "Dashboard User",
      email: "dashboard@example.com",
    }),
  );
  await page.route("**/api/v1/settings", (route) =>
    fulfillJson(route, {
      default_currency: "EUR",
      locale: "es-ES",
      theme: "light",
      auto_categorization_enabled: true,
    }),
  );
  await page.route("**/api/v1/accounts?**", (route) =>
    fulfillJson(route, {
      items: data.accounts,
      total: data.accounts.length,
      limit: 100,
      offset: 0,
    }),
  );
  await page.route("**/api/v1/categories?**", (route) =>
    fulfillJson(route, { items: [], total: 0, limit: 100, offset: 0 }),
  );
  await page.route("**/api/v1/transactions?**", (route) =>
    fulfillJson(route, { items: [], total: 0, limit: 100, offset: 0 }),
  );
  await page.route("**/api/v1/budgets?**", (route) =>
    fulfillJson(route, { items: [], total: 0, limit: 100, offset: 0 }),
  );
  await page.route("**/api/v1/insights/summary", (route) =>
    fulfillJson(route, {
      income: "0.00",
      expenses: "0.00",
      balance: "0.00",
      transaction_count: 0,
      top_categories: [],
      monthly_comparison: [],
      account_balances: data.accountBalances,
      available_months: [],
      expense_categories: [],
      daily_pacing: [],
      savings_rate: 0,
      payflow: null,
    }),
  );
  await page.route("**/api/v1/insights/net-worth", (route) =>
    fulfillJson(route, {
      ...data.netWorth,
      history: [],
    }),
  );
}

function accountTotalCard(page: Page) {
  return page.getByText("Patrimonio total", { exact: true }).locator("../..");
}

function netWorthCard(page: Page) {
  return page.getByText("Patrimonio neto", { exact: true }).locator("../..");
}

test.describe("authoritative net worth amount and currency", () => {
  test("should use endpoint accounts value and EUR when a USD brokerage account is first", async ({
    page,
  }) => {
    await mockDashboard(page, {
      accounts: [
        { id: "brokerage", name: "USD broker", type: "brokerage", currency: "USD" },
        { id: "checking", name: "EUR checking", type: "checking", currency: "EUR" },
      ],
      accountBalances: [
        { account_id: "brokerage", name: "USD broker", total: "500.00" },
        { account_id: "checking", name: "EUR checking", total: "1000.00" },
      ],
      netWorth: {
        currency: "EUR",
        accounts_value: "1000.00",
        investments_value: "550.00",
        net_worth: "1550.00",
      },
    });

    await page.goto("/app");
    await expect(page.getByRole("heading", { name: "Resumen general" })).toBeVisible();

    const totalCard = accountTotalCard(page);
    await expect(totalCard).toContainText("1000,00 €");
    await expect(totalCard).toContainText("2 cuentas");
    await expect(totalCard).not.toContainText("1500,00");
    await expect(totalCard).not.toContainText("US$");

    const breakdown = netWorthCard(page);
    await expect(breakdown).toContainText("1550,00 €");
    await expect(breakdown).toContainText("Cuentas 1000,00 € · Inversiones 550,00 €");
    await expect(breakdown.getByText("550,00 €", { exact: true })).toHaveCount(1);
    await expect(breakdown).not.toContainText("US$");
  });

  test("should fall back to the account-derived EUR currency when endpoint currency is null", async ({
    page,
  }) => {
    await mockDashboard(page, {
      accounts: [{ id: "checking", name: "EUR checking", type: "checking", currency: "EUR" }],
      accountBalances: [{ account_id: "checking", name: "EUR checking", total: "1000.00" }],
      netWorth: {
        currency: null,
        accounts_value: "1000.00",
        investments_value: "550.00",
        net_worth: "1550.00",
      },
    });

    await page.goto("/app");

    await expect(accountTotalCard(page)).toContainText("1000,00 €");
    await expect(netWorthCard(page)).toContainText("1550,00 €");
    await expect(netWorthCard(page)).not.toContainText("US$");
  });

  test("should show zero balances when the financial state is empty", async ({
    page,
  }) => {
    await mockDashboard(page, {
      accounts: [],
      accountBalances: [],
      netWorth: {
        currency: null,
        accounts_value: "0.00",
        investments_value: "0.00",
        net_worth: "0.00",
      },
    });

    await page.goto("/app");

    await expect(accountTotalCard(page)).toContainText("0,00 €");
    await expect(accountTotalCard(page)).toContainText("0 cuentas");
    const breakdown = netWorthCard(page);
    await expect(breakdown).toContainText("Cuentas 0,00 € · Inversiones 0,00 €");
    await expect(breakdown).not.toContainText("US$");
  });
});
