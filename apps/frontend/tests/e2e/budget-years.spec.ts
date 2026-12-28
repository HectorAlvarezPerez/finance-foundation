import { expect, Page, Route, test } from "@playwright/test";

type PeriodType = "monthly" | "annual";

type BudgetRow = {
  id: string;
  year: number;
  category_id: string;
  period_type: PeriodType;
  currency: string;
  amount: string;
  position: number;
};

type SpendRow = { category_id: string; month: number; spent: string };

type CategoryRow = { id: string; name: string; type: "expense"; color: string; icon: null };

type TransactionRow = { id: string; description: string; date: string; amount: string; currency: string };

type Write = { method: string; path: string; year: string | null; body: Record<string, unknown> | null };

const CATEGORIES: CategoryRow[] = [
  { id: "food", name: "Comida", type: "expense", color: "#2563eb", icon: null },
  { id: "home", name: "Hogar", type: "expense", color: "#dc2626", icon: null },
  { id: "travel", name: "Viajes", type: "expense", color: "#16a34a", icon: null },
];

// One more than the largest page the API serves, for categories and budgets alike.
const MANY_CATEGORIES: CategoryRow[] = Array.from({ length: 101 }, (_, index) => {
  const number = String(index + 1).padStart(3, "0");
  return { id: `cat-${number}`, name: `Categoría ${number}`, type: "expense", color: "#2563eb", icon: null };
});

/**
 * 50 monthly budgets of 1 € and 51 annual ones: 50 of 2 € and the last of 777 €.
 * Year total: 50 × 12 + 50 × 2 + 777 = 1477 €. Without the 101st it would be 700 €.
 */
function manyBudgets(year: number): BudgetRow[] {
  return MANY_CATEGORIES.map((category, index) => {
    const amount = index < 50 ? "1.00" : index < 100 ? "2.00" : "777.00";
    return { ...budgetRow(year, category.id, amount, index < 50 ? "monthly" : "annual"), position: index };
  });
}

function budgetRow(year: number, categoryId: string, amount: string, periodType: PeriodType = "monthly"): BudgetRow {
  return {
    id: `${year}-${categoryId}-${periodType}`,
    year,
    category_id: categoryId,
    period_type: periodType,
    currency: "EUR",
    amount,
    position: 0,
  };
}

async function fulfillJson(route: Route, body: unknown, status = 200) {
  await route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

/** Same limits as the real API: 20 rows by default, 100 at most, 422 beyond that. */
async function fulfillPage(route: Route, items: unknown[]) {
  const params = new URL(route.request().url()).searchParams;
  const limit = Number(params.get("limit") ?? 20);
  const offset = Number(params.get("offset") ?? 0);
  if (limit < 1 || limit > 100 || offset < 0) {
    return fulfillJson(route, { detail: "Invalid page" }, 422);
  }
  return fulfillJson(route, { items: items.slice(offset, offset + limit), total: items.length, limit, offset });
}

/** Status for `fail` when the connection drops instead of answering. */
const NO_ANSWER = 0;

/** In-memory budgets API with synthetic data. Transactions stay read-only on purpose. */
class FakeBudgetsApi {
  readonly writes: Write[] = [];
  /** Target year of every copy preview requested, in order. */
  readonly previews: unknown[] = [];
  readonly unexpected: string[] = [];
  private readonly held = new Map<string, Promise<void>>();
  /** Requests answered with a failure, in order. */
  readonly failed: string[] = [];
  private readonly failures = new Map<string, { detail: string; status: number }>();
  private readonly changes = new Map<string, { change: (rows: BudgetRow[]) => BudgetRow[]; times: number }>();

  constructor(
    private budgets: BudgetRow[],
    private readonly spend: Record<number, SpendRow[]> = {},
    private readonly categories: CategoryRow[] = CATEGORIES,
    private readonly transactions: TransactionRow[] = [],
  ) {}

  /** Applies a write from another session just before answering each matching request. */
  changeBefore(request: string, change: (rows: BudgetRow[]) => BudgetRow[], times = 1) {
    this.changes.set(request, { change, times });
  }

  stopChanges() {
    this.changes.clear();
  }

  /** Keeps matching requests waiting until the returned function is called. */
  hold(request: string): () => void {
    let release = () => {};
    this.held.set(request, new Promise<void>((resolve) => { release = resolve; }));
    return () => {
      this.held.delete(request);
      release();
    };
  }

  fail(request: string, detail: string, status = 422) {
    this.failures.set(request, { detail, status });
  }

  recover(request: string) {
    this.failures.delete(request);
  }

  async install(page: Page) {
    // Keep timers running but pin the date the year selector is built from.
    await page.clock.setFixedTime(new Date("2026-12-15T12:00:00"));
    await page.route("**/api/v1/**", (route) => this.handle(route));
  }

  private async handle(route: Route) {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^.*\/api\/v1/, "");
    const method = request.method();
    const body = request.postData() ? (request.postDataJSON() as Record<string, unknown>) : null;
    const year = url.searchParams.get("year");
    const isPreview = path === "/budgets/copy-previous" && body?.dry_run === true;
    const offset = Number(url.searchParams.get("offset") ?? 0);
    const readScope = method === "GET" ? `${year ? ` ${year}` : ""}${offset ? ` offset ${offset}` : ""}` : "";
    const key = isPreview ? "preview" : `${method} ${path}${readScope}`;

    if (method !== "GET" && !isPreview) {
      this.writes.push({ method, path, year, body });
    }
    if (isPreview) this.previews.push(body?.year);

    await this.held.get(key);
    const pending = this.changes.get(key);
    if (pending && pending.times > 0) {
      pending.times -= 1;
      this.budgets = pending.change(this.budgets);
    }
    const failure = this.failures.get(key);
    if (failure) {
      this.failed.push(key);
      if (failure.status === NO_ANSWER) return route.abort("connectionfailed");
      return fulfillJson(route, { detail: failure.detail }, failure.status);
    }

    if (path === "/auth/me") {
      return fulfillJson(route, { id: "user-1", name: "Test User", email: "test@example.com" });
    }
    if (path === "/settings") {
      return fulfillJson(route, {
        default_currency: "EUR",
        locale: "es-ES",
        theme: "light",
        auto_categorization_enabled: true,
      });
    }
    if (method === "GET" && path === "/categories") {
      const type = url.searchParams.get("category_type");
      return fulfillPage(route, this.categories.filter((category) => !type || category.type === type));
    }
    if (method === "GET" && path === "/accounts") return fulfillPage(route, []);
    if (method === "GET" && path === "/insights/summary") {
      return fulfillJson(route, { monthly_comparison: [], account_balances: [], payflow: null });
    }
    if (method === "GET" && path === "/insights/net-worth") {
      return fulfillJson(route, {
        currency: "EUR",
        accounts_value: "0.00",
        investments_value: "0.00",
        net_worth: "0.00",
        history: [],
      });
    }
    if (method === "GET" && path === "/transactions") return fulfillPage(route, this.transactions);
    if (method === "GET" && path === "/budgets/spend") {
      return fulfillJson(route, { year: Number(year), items: this.spend[Number(year)] ?? [] });
    }
    if (method === "GET" && path === "/budgets" && year) {
      const rows = this.ofYear(Number(year));
      if (url.searchParams.get("sort_by") === "amount") {
        rows.sort((left, right) => Number(right.amount) - Number(left.amount));
      }
      return fulfillPage(route, rows);
    }
    if (method === "POST" && path === "/budgets") {
      const created = budgetRow(
        body?.year as number,
        body?.category_id as string,
        body?.amount as string,
        body?.period_type as PeriodType,
      );
      this.budgets.push(created);
      return fulfillJson(route, created, 201);
    }
    if (method === "POST" && path === "/budgets/copy-previous") {
      return fulfillJson(route, this.copyPrevious(body?.year as number, body?.dry_run as boolean));
    }
    if (method === "POST" && path === "/budgets/reorder") {
      const ids = body?.budget_ids as string[];
      this.budgets = this.budgets.map((row) =>
        row.year === Number(year) ? { ...row, position: ids.indexOf(row.id) } : row,
      );
      return route.fulfill({ status: 204 });
    }
    if (method === "POST" && path === "/budgets/batch-delete") {
      const ids = body?.budget_ids as string[];
      this.budgets = this.budgets.filter((row) => !(row.year === Number(year) && ids.includes(row.id)));
      return fulfillJson(route, { deleted_count: ids.length });
    }

    const id = path.match(/^\/budgets\/([^/]+)$/)?.[1];
    if (id && method === "PATCH") {
      this.budgets = this.budgets.map((row) =>
        row.id === id && row.year === body?.year ? { ...row, amount: body?.amount as string } : row,
      );
      return fulfillJson(route, this.budgets.find((row) => row.id === id));
    }
    if (id && method === "DELETE") {
      this.budgets = this.budgets.filter((row) => !(row.id === id && row.year === Number(year)));
      return route.fulfill({ status: 204 });
    }

    this.unexpected.push(`${method} ${path}${url.search}`);
    return fulfillJson(route, { detail: "Unexpected request" }, 404);
  }

  private ofYear(year: number) {
    return this.budgets
      .filter((row) => row.year === year)
      .sort((left, right) => left.position - right.position || left.id.localeCompare(right.id));
  }

  private copyPrevious(year: number, dryRun: boolean) {
    const defined = new Set(this.ofYear(year).map((row) => row.category_id));
    const items = this.ofYear(year - 1).map(({ category_id, period_type, currency, amount }) => ({
      category_id,
      period_type,
      currency,
      amount,
      status: defined.has(category_id) ? "skip" : "copy",
    }));
    if (!dryRun) {
      items
        .filter((item) => item.status === "copy")
        .forEach((item) => this.budgets.push(budgetRow(year, item.category_id, item.amount, item.period_type)));
    }
    return { year, source_year: year - 1, items };
  }
}

async function openBudgets(page: Page, api: FakeBudgetsApi, year?: number) {
  await api.install(page);
  await page.goto("/app/budgets");
  await expect(yearHeading(page, 2026)).toBeVisible();
  if (year) await selectYear(page, year);
}

function yearHeading(page: Page, year: number) {
  return page.getByText(`Presupuestos de ${year}`, { exact: true });
}

async function selectYear(page: Page, year: number) {
  await page.getByLabel("Año", { exact: true }).selectOption(String(year));
}

function budgetCard(page: Page, category: string) {
  return page.getByRole("button", { name: new RegExp(`^Acciones de presupuesto ${category}`) });
}

async function chooseAction(page: Page, category: string, action: "Editar" | "Eliminar") {
  await budgetCard(page, category).click();
  await page.getByRole("button", { name: action, exact: true }).click();
}

test.describe("budgets by year", () => {
  test("should show budgets, totals and spend of the chosen year only", async ({ page }) => {
    const api = new FakeBudgetsApi(
      [budgetRow(2025, "food", "100.00"), budgetRow(2026, "food", "200.00"), budgetRow(2026, "travel", "600.00", "annual")],
      {
        2025: [{ category_id: "food", month: 12, spent: "40.00" }],
        2026: [{ category_id: "food", month: 12, spent: "50.00" }],
      },
    );
    await openBudgets(page, api);

    const totals2026 = page.getByRole("region", { name: "Totales de 2026" });
    await expect(totals2026).toContainText("3000,00 €");
    await expect(totals2026).toContainText("50,00 €");

    await selectYear(page, 2025);

    const totals2025 = page.getByRole("region", { name: "Totales de 2025" });
    await expect(totals2025).toContainText("1200,00 €");
    await expect(totals2025).toContainText("40,00 €");
    await expect(budgetCard(page, "Viajes")).toHaveCount(0);
    expect(api.unexpected).toEqual([]);
  });

  test("should leave next year empty until something is defined", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2026, "food", "200.00")]);
    await openBudgets(page, api, 2027);

    await expect(page.getByText("2027 no tiene presupuestos")).toBeVisible();
    await expect(budgetCard(page, "Comida")).toHaveCount(0);
    expect(api.writes).toEqual([]);
  });

  test("should reach every year since 2000 with next and current year first", async ({ page }) => {
    const api = new FakeBudgetsApi(
      [budgetRow(2001, "home", "75.00"), budgetRow(2026, "food", "200.00")],
      { 2001: [{ category_id: "home", month: 12, spent: "30.00" }] },
    );
    await openBudgets(page, api);

    const options = await page.getByLabel("Año", { exact: true }).getByRole("option").allTextContents();
    expect(options).toEqual(Array.from({ length: 28 }, (_, index) => String(2027 - index)));

    await selectYear(page, 2001);

    const totals = page.getByRole("region", { name: "Totales de 2001" });
    await expect(totals).toContainText("900,00 €");
    await expect(totals).toContainText("30,00 €");
    await expect(budgetCard(page, "Hogar")).toBeVisible();
    await expect(page.getByRole("button", { name: "Copiar de 2000" })).toBeVisible();
    expect(api.writes).toEqual([]);
  });

  test("should not offer copying into the first year", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2026, "food", "200.00")]);
    await openBudgets(page, api, 2000);

    await expect(page.getByText("2000 no tiene presupuestos")).toBeVisible();
    await expect(page.getByRole("button", { name: /1999/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Nuevo presupuesto" })).toBeVisible();
  });

  test("should keep the chosen year when an earlier year answers late", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2025, "travel", "100.00"), budgetRow(2027, "home", "300.00")]);
    const release2025 = api.hold("GET /budgets 2025");
    await openBudgets(page, api);

    await selectYear(page, 2025);
    await selectYear(page, 2027);
    await expect(budgetCard(page, "Hogar")).toBeVisible();

    const lateAnswer = page.waitForResponse((response) => response.url().includes("sort_order=asc&year=2025"));
    release2025();
    await lateAnswer;

    await expect(yearHeading(page, 2027)).toBeVisible();
    await expect(budgetCard(page, "Hogar")).toBeVisible();
    await expect(budgetCard(page, "Viajes")).toHaveCount(0);
  });

  test("should not carry the selection for deletion into another year", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2026, "food", "200.00"), budgetRow(2025, "food", "100.00")]);
    await openBudgets(page, api);
    await page.getByLabel("Seleccionar presupuesto Comida").check();
    await expect(page.getByText("1 seleccionado")).toBeVisible();

    await selectYear(page, 2025);

    await expect(budgetCard(page, "Comida")).toBeVisible();
    await expect(page.getByText("1 seleccionado")).toHaveCount(0);
  });

  test("should create, edit and delete within the chosen year without touching the previous one", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2026, "food", "200.00")]);
    await openBudgets(page, api, 2027);

    await page.getByRole("button", { name: "Nuevo presupuesto" }).click();
    const createDialog = page.getByRole("dialog", { name: "Nuevo presupuesto de 2027" });
    await createDialog.getByLabel("Categoría del presupuesto").selectOption("food");
    await createDialog.getByLabel("Importe del presupuesto").fill("250");
    await createDialog.getByRole("button", { name: "Crear presupuesto" }).click();
    await expect(budgetCard(page, "Comida")).toBeVisible();

    await chooseAction(page, "Comida", "Editar");
    const editDialog = page.getByRole("dialog", { name: "Editar presupuesto de 2027" });
    await editDialog.getByLabel("Importe del presupuesto").fill("275");
    await editDialog.getByRole("button", { name: "Guardar cambios" }).click();
    await expect(page.getByText("275,00 €").first()).toBeVisible();

    await chooseAction(page, "Comida", "Eliminar");
    await page.getByRole("dialog").getByRole("button", { name: "Eliminar" }).click();
    await expect(page.getByText("2027 no tiene presupuestos")).toBeVisible();

    expect(api.writes.map(({ method, year, body }) => [method, year ?? body?.year])).toEqual([
      ["POST", 2027],
      ["PATCH", 2027],
      ["DELETE", "2027"],
    ]);

    await selectYear(page, 2026);
    await expect(page.getByText("200,00 €").first()).toBeVisible();
  });

  test("should delete a selection and reorder only within the chosen year", async ({ page }) => {
    const api = new FakeBudgetsApi([
      budgetRow(2025, "food", "100.00"),
      budgetRow(2025, "travel", "80.00"),
      budgetRow(2025, "home", "60.00"),
      budgetRow(2026, "home", "90.00"),
    ]);
    await openBudgets(page, api, 2025);

    const cards = page.locator('[draggable="true"]');
    await cards.filter({ hasText: "Hogar" }).dragTo(cards.filter({ hasText: "Comida" }));
    await expect(cards.first()).toContainText("Hogar");
    await page.getByLabel("Seleccionar presupuesto Hogar").check();
    await page.getByRole("button", { name: "Eliminar seleccionados" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Eliminar" }).click();

    await expect(page.getByText("Eliminados de 2025: 1 presupuesto")).toBeVisible();
    await expect(budgetCard(page, "Hogar")).toHaveCount(0);
    expect(api.writes).toEqual([
      {
        method: "POST",
        path: "/budgets/reorder",
        year: "2025",
        body: { budget_ids: ["2025-home-monthly", "2025-food-monthly", "2025-travel-monthly"] },
      },
      {
        method: "POST",
        path: "/budgets/batch-delete",
        year: "2025",
        body: { budget_ids: ["2025-home-monthly"] },
      },
    ]);
  });

  test("should explain a load failure and recover without showing false zeros", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2025, "food", "100.00")]);
    api.fail("GET /budgets 2025", "Servicio no disponible");
    await openBudgets(page, api, 2025);

    const alert = page.getByRole("alert").filter({ hasText: "No se pudieron cargar los presupuestos de 2025" });
    await expect(alert).toContainText("Servicio no disponible");
    await expect(page.getByRole("region", { name: "Totales de 2025" })).toHaveCount(0);
    await expect(page.getByText("2025 no tiene presupuestos")).toHaveCount(0);

    api.recover("GET /budgets 2025");
    await alert.getByRole("button", { name: "Reintentar" }).click();

    await expect(budgetCard(page, "Comida")).toBeVisible();
    await expect(alert).toHaveCount(0);
  });

  test("should tell apart an empty year from filters without matches", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2026, "food", "200.00")]);
    await openBudgets(page, api);

    await page.getByRole("button", { name: "Anuales" }).click();
    await expect(page.getByText("Ningún presupuesto coincide con los filtros")).toBeVisible();
    await page.getByRole("button", { name: "Quitar filtros" }).click();

    await expect(budgetCard(page, "Comida")).toBeVisible();
  });
});

test.describe("years with more budgets than one page of the API", () => {
  test("should include the 101st budget in totals, cards and filters", async ({ page }) => {
    const api = new FakeBudgetsApi(
      manyBudgets(2026),
      { 2026: [{ category_id: "cat-101", month: 12, spent: "77.70" }] },
      MANY_CATEGORIES,
    );
    await openBudgets(page, api);

    await expect(page.getByText("101 total")).toBeVisible();
    const totals = page.getByRole("region", { name: "Totales de 2026" });
    await expect(totals).toContainText("Presupuestado al mes50,00 €");
    await expect(totals).toContainText("Presupuestado en 20261477,00 €");
    await expect(totals).toContainText("Disponible en 20261399,30 €");

    await page.getByRole("button", { name: "Anuales" }).click();
    await expect(page.getByText("51 total")).toBeVisible();
    await page.getByLabel("Filtrar por categoría").selectOption({ label: "Categoría 101" });
    await expect(budgetCard(page, "Categoría")).toHaveCount(1);
    await expect(budgetCard(page, "Categoría 101")).toBeVisible();
    await expect(page.locator('[draggable="true"]')).toContainText("777,00 €");
    expect(api.unexpected).toEqual([]);
  });

  test("should reorder the whole year and delete the 101st budget", async ({ page }) => {
    const api = new FakeBudgetsApi(manyBudgets(2026), {}, MANY_CATEGORIES);
    await openBudgets(page, api);

    const cards = page.locator('[draggable="true"]');
    await cards.nth(1).dragTo(cards.nth(0));
    await expect(cards.first()).toContainText("Categoría 002");
    await expect.poll(() => api.writes.length).toBe(1);
    const ids = manyBudgets(2026).map((row) => row.id);
    expect(api.writes[0].body).toEqual({ budget_ids: [ids[1], ids[0], ...ids.slice(2)] });

    await page.getByLabel("Filtrar por categoría").selectOption({ label: "Categoría 101" });
    await page.getByLabel("Seleccionar presupuesto Categoría 101").check();
    await page.getByRole("button", { name: "Eliminar seleccionados" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Eliminar" }).click();

    await expect(page.getByText("Eliminados de 2026: 1 presupuesto")).toBeVisible();
    await expect(page.getByRole("region", { name: "Totales de 2026" })).toContainText("Presupuestado en 2026700,00 €");
    expect(api.writes[1]).toMatchObject({ path: "/budgets/batch-delete", year: "2026", body: { budget_ids: [ids[100]] } });
  });

  test("should show no amounts when a later page fails and all of them after retrying", async ({ page }) => {
    const api = new FakeBudgetsApi(manyBudgets(2025), {}, MANY_CATEGORIES);
    api.fail("GET /budgets 2025 offset 99", "Página no disponible");
    await openBudgets(page, api, 2025);

    const alert = page.getByRole("alert").filter({ hasText: "No se pudieron cargar los presupuestos de 2025" });
    await expect(alert).toContainText("Página no disponible");
    const totals = page.getByRole("region", { name: "Totales de 2025" });
    await expect(totals).toHaveCount(0);
    await expect(budgetCard(page, "Categoría")).toHaveCount(0);

    api.recover("GET /budgets 2025 offset 99");
    await alert.getByRole("button", { name: "Reintentar" }).click();

    await expect(totals).toContainText("1477,00 €");
  });

  test("should not mix years when the year changes between pages", async ({ page }) => {
    const api = new FakeBudgetsApi([...manyBudgets(2025), budgetRow(2027, "cat-001", "300.00")], {}, MANY_CATEGORIES);
    const releaseSecondPage = api.hold("GET /budgets 2025 offset 99");
    await openBudgets(page, api);

    const isSecondPage = (url: string) => url.includes("year=2025") && url.includes("offset=99");
    const secondPageRequest = page.waitForRequest((request) => isSecondPage(request.url()));
    await selectYear(page, 2025);
    await secondPageRequest;
    await expect(page.getByRole("region", { name: /^Totales/ })).toHaveCount(0);
    await expect(budgetCard(page, "Categoría")).toHaveCount(0);

    await selectYear(page, 2027);
    const totals2027 = page.getByRole("region", { name: "Totales de 2027" });
    await expect(totals2027).toContainText("3600,00 €");
    const secondPageResponse = page.waitForResponse((response) => isSecondPage(response.url()));
    releaseSecondPage();
    await secondPageResponse;

    await expect(page.getByText("1 total", { exact: true })).toBeVisible();
    await expect(totals2027).toContainText("3600,00 €");

    await selectYear(page, 2025);
    await expect(page.getByRole("region", { name: "Totales de 2025" })).toContainText("1477,00 €");
  });

  test("should total the current list when another session deletes and copies between pages", async ({ page }) => {
    const copied = { ...MANY_CATEGORIES[0], id: "cat-102", name: "Categoría 102" };
    const api = new FakeBudgetsApi(manyBudgets(2025), {}, [...MANY_CATEGORIES, copied]);
    // The total stays at 101 while the row at position 0 goes and another arrives at 101.
    api.changeBefore("GET /budgets 2025 offset 99", (rows) => [
      ...rows.filter((row) => row.category_id !== "cat-001"),
      { ...budgetRow(2025, "cat-102", "50.00", "annual"), position: 101 },
    ]);
    await openBudgets(page, api, 2025);

    await expect(page.getByText("101 total")).toBeVisible();
    // 1477 - 1 × 12 + 50. Mixing both versions would add up to 750.
    await expect(page.getByRole("region", { name: "Totales de 2025" })).toContainText("Presupuestado en 20251515,00 €");
    const categoryFilter = page.getByLabel("Filtrar por categoría");
    await expect(categoryFilter.getByRole("option", { name: "Categoría 001" })).toHaveCount(0);
    await categoryFilter.selectOption({ label: "Categoría 101" });
    await expect(budgetCard(page, "Categoría 101")).toBeVisible();
  });

  test("should total amounts of the same moment when they are edited between pages", async ({ page }) => {
    const api = new FakeBudgetsApi(manyBudgets(2025), {}, MANY_CATEGORIES);
    const edited: Record<string, string> = { "cat-001": "5.00", "cat-101": "700.00" };
    api.changeBefore("GET /budgets 2025 offset 99", (rows) =>
      rows.map((row) => ({ ...row, amount: edited[row.category_id] ?? row.amount })),
    );
    await openBudgets(page, api, 2025);

    // 1477 + 4 × 12 - 77. Mixing both versions would add up to 1400.
    await expect(page.getByRole("region", { name: "Totales de 2025" })).toContainText("Presupuestado en 20251448,00 €");
  });

  test("should show no amounts for a year that never settles and leave other years alone", async ({ page }) => {
    const api = new FakeBudgetsApi([...manyBudgets(2025), budgetRow(2027, "cat-001", "300.00")], {}, MANY_CATEGORIES);
    let amount = 1;
    api.changeBefore(
      "GET /budgets 2025 offset 99",
      (rows) => {
        amount += 1;
        return rows.map((row) =>
          row.year === 2025 && row.category_id === "cat-001" ? { ...row, amount: `${amount}.00` } : row,
        );
      },
      Infinity,
    );
    await openBudgets(page, api, 2025);

    const alert = page.getByRole("alert").filter({ hasText: "No se pudieron cargar los presupuestos de 2025" });
    await expect(alert).toContainText("Los datos han cambiado durante la carga");
    await expect(page.getByRole("region", { name: /^Totales/ })).toHaveCount(0);
    await expect(budgetCard(page, "Categoría")).toHaveCount(0);

    await selectYear(page, 2027);
    await expect(page.getByRole("region", { name: "Totales de 2027" })).toContainText("3600,00 €");
    await expect(alert).toHaveCount(0);

    api.stopChanges();
    await selectYear(page, 2025);
    const expected = 1477 + (amount - 1) * 12;
    await expect(page.getByRole("region", { name: "Totales de 2025" })).toContainText(`Presupuestado en 2025${expected},00 €`);
  });

  test("should list every expense of a budget with more than one page of them", async ({ page }) => {
    const transactions = Array.from({ length: 101 }, (_, index) => ({
      id: `tx-${index + 1}`,
      description: `Gasto ${index + 1}`,
      date: "2026-03-10",
      amount: "-1.00",
      currency: "EUR",
    }));
    const api = new FakeBudgetsApi(
      [budgetRow(2026, "food", "200.00", "annual")],
      { 2026: [{ category_id: "food", month: 3, spent: "101.00" }] },
      CATEGORIES,
      transactions,
    );
    await openBudgets(page, api);
    await budgetCard(page, "Comida").click();
    await page.getByRole("button", { name: "Ver transacciones" }).click();

    const breakdown = page.getByRole("dialog", { name: "Desglose · Comida" });
    await expect(breakdown.getByText(/^Gasto \d+$/)).toHaveCount(101);
    await expect(breakdown).toContainText("101,00 €");
  });

  test("should count all of them on the dashboard and list the largest", async ({ page }) => {
    const api = new FakeBudgetsApi([...manyBudgets(2026), ...manyBudgets(2025)], {}, MANY_CATEGORIES);
    await api.install(page);
    await page.goto("/app");

    await expect(page.getByText("Definidos para 2026").locator("..")).toContainText(/^101/);
    await expect(page.getByText("777,00 €")).toBeVisible();
    await expect(page.getByText("Categoría 101", { exact: true })).toBeVisible();
  });

  test("should not show a false zero on the dashboard when budgets fail to load", async ({ page }) => {
    const api = new FakeBudgetsApi(manyBudgets(2026), {}, MANY_CATEGORIES);
    api.fail("GET /budgets 2026", "Presupuestos no disponibles");
    await api.install(page);
    await page.goto("/app");

    await expect(page.getByText("Presupuestos no disponibles")).toBeVisible();
    await expect(page.getByText("Definidos para 2026")).toHaveCount(0);
  });
});

function errorScreen(page: Page) {
  return page.getByRole("heading", { name: "Se ha producido un error" });
}

const READ_FAILURES = [
  { name: "is rejected", status: 422, detail: "Página no disponible" },
  { name: "gets a 503", status: 503, detail: "Se ha producido un error inesperado" },
  { name: "loses the connection", status: NO_ANSWER, detail: "Se ha producido un error inesperado" },
];

test.describe("reloading after a write", () => {
  function editableBudgets() {
    // Year total: 1477 - 1 × 12 + 100 × 12 = 2665 €, and 3865 € once the first one is 200 €.
    return manyBudgets(2026).map((row) => (row.category_id === "cat-001" ? { ...row, amount: "100.00" } : row));
  }

  async function changeFirstAmount(page: Page, amount: string) {
    await chooseAction(page, "Categoría 001", "Editar");
    const dialog = page.getByRole("dialog", { name: "Editar presupuesto de 2026" });
    await dialog.getByLabel("Importe del presupuesto").fill(amount);
    await dialog.getByRole("button", { name: "Guardar cambios" }).click();
    return dialog;
  }

  for (const { name, status, detail } of READ_FAILURES) {
    test(`should hide outdated budgets when an edit is saved but its reload ${name}`, async ({ page }) => {
      const api = new FakeBudgetsApi([...editableBudgets(), budgetRow(2025, "cat-001", "300.00")], {}, MANY_CATEGORIES);
      await openBudgets(page, api);
      const totals2026 = page.getByRole("region", { name: "Totales de 2026" });
      await expect(totals2026).toContainText("Presupuestado en 20262665,00 €");
      await page.getByLabel("Seleccionar presupuesto Categoría 002").check();

      api.fail("GET /budgets 2026 offset 99", detail, status);
      const dialog = await changeFirstAmount(page, "200");

      const alert = page.getByRole("alert").filter({ hasText: detail });
      const expectNothingOutdated = async (failures: number) => {
        await expect.poll(() => api.failed.length).toBe(failures);
        await expect(errorScreen(page)).toHaveCount(0);
        await expect(alert).toBeVisible();
        await expect(totals2026).toHaveCount(0);
        await expect(page.getByText("100,00 €")).toHaveCount(0);
        await expect(budgetCard(page, "Categoría")).toHaveCount(0);
        await expect(page.getByLabel(/^Seleccionar presupuesto/)).toHaveCount(0);
        await expect(page.getByRole("button", { name: "Eliminar seleccionados" })).toHaveCount(0);
        await expect(alert).toContainText("Presupuesto de 2026 actualizado, pero no se pudieron volver a cargar los datos");
        await expect(alert).toContainText("El cambio está guardado");
      };
      await expectNothingOutdated(1);
      await expect(dialog).toHaveCount(0);
      await expect(alert).toBeFocused();

      await alert.getByRole("button", { name: "Reintentar" }).click();
      await expectNothingOutdated(2);

      await selectYear(page, 2025);
      await expect(page.getByRole("region", { name: "Totales de 2025" })).toContainText("3600,00 €");
      await expect(alert).toHaveCount(0);
      await selectYear(page, 2026);
      await expectNothingOutdated(3);

      api.recover("GET /budgets 2026 offset 99");
      await alert.getByRole("button", { name: "Reintentar" }).click();

      await expect(totals2026).toContainText("Presupuestado en 20263865,00 €");
      await expect(page.locator('[draggable="true"]').first()).toContainText("200,00 €");
      await expect(alert).toHaveCount(0);
      await expect(page.locator(":focus")).toContainText("Presupuestos de 2026");
      await expect(page.getByLabel("Seleccionar presupuesto Categoría 002")).not.toBeChecked();
      expect(api.writes).toHaveLength(1);
      expect(api.writes[0]).toMatchObject({ method: "PATCH", body: { year: 2026, amount: "200" } });
    });
  }

  for (const read of ["GET /budgets 2026", "GET /budgets/spend 2026", "GET /categories"]) {
    test(`should offer a retry on the page when ${read} gets a 503`, async ({ page }) => {
      const api = new FakeBudgetsApi([budgetRow(2026, "food", "200.00")]);
      api.fail(read, "", 503);
      await api.install(page);
      await page.goto("/app/budgets");

      const alert = page.getByRole("alert").filter({ hasText: "No se pudieron cargar los presupuestos de 2026" });
      await expect(alert).toBeVisible();
      await expect(errorScreen(page)).toHaveCount(0);
      await expect(page.getByRole("region", { name: "Totales de 2026" })).toHaveCount(0);

      api.recover(read);
      await alert.getByRole("button", { name: "Reintentar" }).click();
      await expect(budgetCard(page, "Comida")).toBeVisible();
      expect(api.writes).toEqual([]);
    });
  }

  for (const status of [503, NO_ANSWER]) {
    test(`should never report as saved a write that ${status ? "gets a 503" : "gets no answer"}`, async ({ page }) => {
      const api = new FakeBudgetsApi(editableBudgets(), {}, MANY_CATEGORIES);
      api.fail("PATCH /budgets/2026-cat-001-monthly", "", status);
      await openBudgets(page, api);

      await changeFirstAmount(page, "200");

      // Failed writes keep using the error screen of the whole app.
      await expect(errorScreen(page)).toBeVisible();
      await expect(page.getByText(/actualizado|está guardado/)).toHaveCount(0);
      expect(api.writes).toHaveLength(1);
    });
  }

  test("should show the saved amount while the list is being read again", async ({ page }) => {
    const api = new FakeBudgetsApi(editableBudgets(), {}, MANY_CATEGORIES);
    await openBudgets(page, api);
    const totals = page.getByRole("region", { name: "Totales de 2026" });
    await expect(totals).toContainText("Presupuestado en 20262665,00 €");

    const release = api.hold("GET /budgets 2026 offset 99");
    await changeFirstAmount(page, "200");
    await expect(totals).toContainText("Presupuestado en 20263865,00 €");

    const reloaded = page.waitForResponse((response) => response.url().includes("offset=99"));
    release();
    await reloaded;
    await expect(totals).toContainText("Presupuestado en 20263865,00 €");
  });

  test("should keep the form and the amounts when the write itself fails", async ({ page }) => {
    const api = new FakeBudgetsApi(editableBudgets(), {}, MANY_CATEGORIES);
    api.fail("PATCH /budgets/2026-cat-001-monthly", "Importe no válido");
    await openBudgets(page, api);

    const dialog = await changeFirstAmount(page, "200");

    await expect(dialog.getByRole("alert")).toHaveText("Importe no válido");
    await expect(page.getByText(/Presupuesto de 2026 actualizado/)).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Totales de 2026" })).toContainText("2665,00 €");
  });

  test("should report a failed write as not saved even when the reload fails too", async ({ page }) => {
    const api = new FakeBudgetsApi([budgetRow(2026, "food", "100.00"), budgetRow(2026, "home", "90.00")]);
    await openBudgets(page, api);
    const cards = page.locator('[draggable="true"]');
    await expect(cards).toHaveCount(2);
    api.fail("POST /budgets/reorder", "Orden rechazado");
    api.fail("GET /budgets 2026", "Servicio no disponible");

    await cards.nth(1).dragTo(cards.nth(0));

    const alert = page.getByRole("alert").filter({ hasText: "Servicio no disponible" });
    await expect(alert).toContainText("No se pudo guardar el orden de 2026: Orden rechazado");
    await expect(alert).toContainText("No se pudieron cargar los presupuestos de 2026");
    await expect(alert).not.toContainText("guardado");
    await expect(cards).toHaveCount(0);
  });
});

test.describe("editing while the list cannot be read", () => {
  const EDITED = "Comida · Mensual (cada mes)";
  const READ = "GET /budgets 2026";

  function editDialog(page: Page) {
    return page.getByRole("dialog", { name: "Editar presupuesto de 2026" });
  }

  function amountField(page: Page) {
    return editDialog(page).getByLabel("Importe del presupuesto");
  }

  function draftNotice(page: Page) {
    return page.getByRole("region", { name: "Cambios sin guardar de 2026" });
  }

  function readFailure(page: Page) {
    return page.getByRole("alert").filter({ hasText: "Presupuesto de 2026 eliminado, pero no se pudieron volver a cargar" });
  }

  /** Deletes another budget and leaves its reload waiting, about to fail. */
  async function openWithPendingFailure(
    page: Page,
    status = 422,
    { budgets = [], transactions = [] }: { budgets?: BudgetRow[]; transactions?: TransactionRow[] } = {},
  ) {
    const api = new FakeBudgetsApi(
      [
        budgetRow(2025, "food", "70.00"),
        budgetRow(2026, "food", "100.00"),
        budgetRow(2026, "home", "90.00"),
        ...budgets,
      ],
      {},
      CATEGORIES,
      transactions,
    );
    await openBudgets(page, api);
    await expect(budgetCard(page, "Hogar")).toBeVisible();
    const release = api.hold(READ);
    api.fail(READ, "Servicio no disponible", status);
    await chooseAction(page, "Hogar", "Eliminar");
    await page.getByRole("dialog").getByRole("button", { name: "Eliminar" }).click();
    await expect(budgetCard(page, "Hogar")).toHaveCount(0);
    return { api, release };
  }

  /** Leaves an edit of 100 € changed to 150 € interrupted by a failed reload. */
  async function interruptEdit(page: Page, others?: Parameters<typeof openWithPendingFailure>[2]) {
    const { api, release } = await openWithPendingFailure(page, 422, others);
    await chooseAction(page, "Comida", "Editar");
    await amountField(page).fill("150");
    release();
    await expect(readFailure(page)).toBeVisible();
    return api;
  }

  async function retry(page: Page, api: FakeBudgetsApi) {
    api.recover(READ);
    await readFailure(page).getByRole("button", { name: "Reintentar" }).click();
    await expect(readFailure(page)).toHaveCount(0);
  }

  function resumeButton(page: Page) {
    return page.getByRole("button", { name: `Continuar edición de ${EDITED}` });
  }

  for (const { name, status } of READ_FAILURES) {
    test(`should keep a changed edit when the reload ${name} and save it once recovered`, async ({ page }) => {
      const { api, release } = await openWithPendingFailure(page, status);
      await page.getByLabel("Seleccionar presupuesto Comida").check();
      await chooseAction(page, "Comida", "Editar");
      await amountField(page).fill("150");

      release();

      await expect(readFailure(page)).toBeFocused();
      await expect(errorScreen(page)).toHaveCount(0);
      await expect(editDialog(page)).toHaveCount(0);
      await expect(page.getByText("100,00 €")).toHaveCount(0);
      await expect(budgetCard(page, "Comida")).toHaveCount(0);
      await expect(draftNotice(page)).toContainText(`Cambios sin guardar en ${EDITED}`);
      await expect(resumeButton(page)).toHaveCount(0);

      await selectYear(page, 2025);
      await expect(page.getByRole("region", { name: "Totales de 2025" })).toContainText("840,00 €");
      await expect(page.getByText(/Cambios sin guardar/)).toHaveCount(0);
      await selectYear(page, 2026);
      await expect.poll(() => api.failed.length).toBe(2);
      await expect(draftNotice(page)).toBeVisible();

      await retry(page, api);
      await expect(resumeButton(page)).toBeFocused();
      await expect(page.getByLabel("Seleccionar presupuesto Comida")).not.toBeChecked();
      expect(api.writes.map((write) => write.method)).toEqual(["DELETE"]);

      await page.keyboard.press("Enter");
      await expect(amountField(page)).toHaveValue("150");
      await expect(editDialog(page).getByRole("alert")).toHaveCount(0);
      await editDialog(page).getByRole("button", { name: "Guardar cambios" }).click();

      await expect(editDialog(page)).toHaveCount(0);
      await expect(draftNotice(page)).toHaveCount(0);
      await expect(page.locator(":focus")).toContainText("Presupuestos de 2026");
      await expect(page.getByRole("region", { name: "Totales de 2026" })).toContainText("1800,00 €");
      expect(api.writes.map(({ method, body }) => [method, body?.year, body?.amount])).toEqual([
        ["DELETE", undefined, undefined],
        ["PATCH", 2026, "150"],
      ]);
    });
  }

  test("should warn before replacing a value changed elsewhere", async ({ page }) => {
    const api = await interruptEdit(page);
    api.changeBefore(READ, (rows) =>
      rows.map((row) => (row.id === "2026-food-monthly" ? { ...row, amount: "120.00" } : row)),
    );
    await retry(page, api);
    await resumeButton(page).click();

    const conflict = editDialog(page).getByRole("alert");
    await expect(conflict).toContainText("ha cambiado desde que empezaste a editarlo");
    await expect(conflict).toContainText("120,00 €");
    await expect(amountField(page)).toHaveValue("150");
    await expect(editDialog(page).getByRole("button", { name: "Guardar cambios" })).toHaveCount(0);

    // Closing the dialog keeps both the draft and the warning.
    await page.keyboard.press("Escape");
    await resumeButton(page).click();
    await expect(amountField(page)).toHaveValue("150");
    await expect(conflict).toBeVisible();
    expect(api.writes.map((write) => write.method)).toEqual(["DELETE"]);

    await conflict.getByRole("button", { name: "Usar los valores actuales" }).click();
    await expect(amountField(page)).toHaveValue("120.00");
    await expect(conflict).toHaveCount(0);
    await amountField(page).fill("160");
    await editDialog(page).getByRole("button", { name: "Guardar cambios" }).click();

    await expect(page.getByRole("region", { name: "Totales de 2026" })).toContainText("1920,00 €");
    expect(api.writes.map((write) => write.method)).toEqual(["DELETE", "PATCH"]);
  });

  test("should replace a value changed elsewhere only when asked to", async ({ page }) => {
    const api = await interruptEdit(page);
    api.changeBefore(READ, (rows) =>
      rows.map((row) => (row.id === "2026-food-monthly" ? { ...row, amount: "120.00" } : row)),
    );
    await retry(page, api);
    await resumeButton(page).click();

    await editDialog(page).getByRole("button", { name: "Sustituir y guardar" }).click();

    await expect(page.getByRole("region", { name: "Totales de 2026" })).toContainText("1800,00 €");
    expect(api.writes.at(-1)).toMatchObject({ method: "PATCH", body: { year: 2026, amount: "150" } });
  });

  test("should not save a draft of a budget deleted elsewhere", async ({ page }) => {
    const api = await interruptEdit(page);
    api.changeBefore(READ, (rows) => rows.filter((row) => row.id !== "2026-food-monthly"));
    await retry(page, api);
    await resumeButton(page).click();

    await expect(editDialog(page).getByRole("alert")).toContainText("ya no existe en 2026");
    await expect(editDialog(page).getByRole("button", { name: "Guardar cambios" })).toBeDisabled();
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: `Descartar borrador de ${EDITED}` }).click();

    await expect(draftNotice(page)).toHaveCount(0);
    await expect(page.locator(":focus")).toContainText("Presupuestos de 2026");
    expect(api.writes.map((write) => write.method)).toEqual(["DELETE"]);
  });

  test("should keep the draft when saving it is rejected and the reload fails", async ({ page }) => {
    const { api, release } = await openWithPendingFailure(page);
    const answerWrite = api.hold("PATCH /budgets/2026-food-monthly");
    api.fail("PATCH /budgets/2026-food-monthly", "Importe no válido");
    await chooseAction(page, "Comida", "Editar");
    await amountField(page).fill("150");
    await editDialog(page).getByRole("button", { name: "Guardar cambios" }).click();
    await expect(editDialog(page).getByRole("button", { name: "Guardando…" })).toBeVisible();

    release();
    await expect.poll(() => api.failed).toEqual([READ]);
    await expect(editDialog(page)).toBeVisible();
    answerWrite();

    await expect(readFailure(page)).toContainText("No se pudo actualizar el presupuesto de 2026: Importe no válido");
    await expect(editDialog(page)).toHaveCount(0);
    await retry(page, api);
    await resumeButton(page).click();
    await expect(amountField(page)).toHaveValue("150");
    expect(api.writes.map((write) => write.method)).toEqual(["DELETE", "PATCH"]);
  });

  test("should close an edit without changes and leave no draft", async ({ page }) => {
    const { api, release } = await openWithPendingFailure(page);
    await chooseAction(page, "Comida", "Editar");
    await expect(amountField(page)).toHaveValue("100.00");

    release();

    await expect(readFailure(page)).toBeFocused();
    await expect(editDialog(page)).toHaveCount(0);
    await expect(draftNotice(page)).toHaveCount(0);
    await retry(page, api);
    await expect(budgetCard(page, "Comida")).toBeVisible();
  });

  test("should leave a new budget being filled in open", async ({ page }) => {
    const { api, release } = await openWithPendingFailure(page);
    await page.getByRole("button", { name: "Nuevo presupuesto" }).click();
    const dialog = page.getByRole("dialog", { name: "Nuevo presupuesto de 2026" });
    await dialog.getByLabel("Categoría del presupuesto").selectOption("travel");
    await dialog.getByLabel("Importe del presupuesto").fill("80");

    release();

    await expect(readFailure(page)).toHaveCount(1);
    await expect(dialog.getByLabel("Importe del presupuesto")).toHaveValue("80");
    api.recover(READ);
    await dialog.getByRole("button", { name: "Crear presupuesto" }).click();

    await expect(budgetCard(page, "Viajes")).toBeVisible();
    await expect(draftNotice(page)).toHaveCount(0);
    expect(api.writes.map((write) => write.method)).toEqual(["DELETE", "POST"]);
  });

  /** The recovered draft still holds 150 €. Leaves it waiting again. */
  async function expectDraftKept(page: Page) {
    await expect(errorScreen(page)).toHaveCount(0);
    await resumeButton(page).click();
    await expect(amountField(page)).toHaveValue("150");
    await page.keyboard.press("Escape");
    await expect(editDialog(page)).toHaveCount(0);
  }

  async function expectNoDraftIn2025(page: Page) {
    await selectYear(page, 2025);
    await expect(budgetCard(page, "Comida")).toBeVisible();
    await expect(page.getByText(/Cambios sin guardar/)).toHaveCount(0);
    await selectYear(page, 2026);
    await expect(draftNotice(page)).toBeVisible();
  }

  for (const { name, status } of READ_FAILURES) {
    for (const { pageName, request } of [
      { pageName: "first", request: "GET /transactions" },
      { pageName: "second", request: "GET /transactions offset 99" },
    ]) {
      test(`should keep the draft when the ${pageName} page of transactions ${name}`, async ({ page }) => {
        const transactions = Array.from({ length: 101 }, (_, index) => ({
          id: `tx-${index + 1}`,
          description: `Gasto ${index + 1}`,
          date: "2026-03-10",
          amount: "-1.00",
          currency: "EUR",
        }));
        const travel = budgetRow(2026, "travel", "600.00", "annual");
        const api = await interruptEdit(page, { budgets: [travel], transactions });
        await retry(page, api);
        api.fail(request, "Transacciones no disponibles", status);
        const failures = () => api.failed.filter((key) => key === request).length;
        const breakdown = page.getByRole("dialog", { name: "Desglose · Viajes" });
        const openBreakdown = async () => {
          await budgetCard(page, "Viajes").click();
          await page.getByRole("button", { name: "Ver transacciones" }).click();
        };
        const expectFailure = async (count: number) => {
          await expect.poll(failures).toBe(count);
          await expect(errorScreen(page)).toHaveCount(0);
          await expect(breakdown.getByRole("alert")).toContainText("No se pudieron cargar las transacciones");
          await expect(breakdown.getByText(/^Gasto \d+$/)).toHaveCount(0);
          await expect(breakdown).not.toContainText("Total gastado");
        };

        await openBreakdown();
        await expectFailure(1);
        await breakdown.getByRole("button", { name: "Reintentar" }).click();
        await expectFailure(2);
        await expect(breakdown).toBeFocused();
        await breakdown.getByRole("button", { name: "Cerrar" }).click();
        await expect(breakdown).toHaveCount(0);
        await expect(budgetCard(page, "Viajes")).toBeFocused();
        await expectDraftKept(page);

        await openBreakdown();
        await expectFailure(3);
        api.recover(request);
        await breakdown.getByRole("button", { name: "Reintentar" }).click();
        await expect(breakdown.getByText(/^Gasto \d+$/)).toHaveCount(101);
        await expect(breakdown).toBeFocused();
        await page.keyboard.press("Escape");

        await expectDraftKept(page);
        await expectNoDraftIn2025(page);
        expect(api.writes.map((write) => write.method)).toEqual(["DELETE"]);
      });
    }

    test(`should keep the draft when the copy preview ${name} and copy only when confirmed`, async ({ page }) => {
      const api = await interruptEdit(page, { budgets: [budgetRow(2025, "home", "40.00")] });
      await retry(page, api);
      api.fail("preview", "Vista previa no disponible", status);
      const failures = () => api.failed.filter((key) => key === "preview").length;
      const trigger = page.getByRole("button", { name: "Copiar de 2025" });
      const dialog = page.getByRole("dialog", { name: "Copiar presupuestos de 2025 a 2026" });
      const confirm = dialog.getByRole("button", { name: /^Copiar \d/ });
      const expectFailure = async (count: number) => {
        await expect.poll(failures).toBe(count);
        await expect(errorScreen(page)).toHaveCount(0);
        await expect(dialog.getByRole("alert")).toBeVisible();
        await expect(dialog.getByRole("status")).toHaveText("No hay vista previa. No se ha copiado nada.");
        await expect(dialog.getByRole("listitem")).toHaveCount(0);
        await expect(confirm).toHaveCount(0);
      };

      await trigger.click();
      await expectFailure(1);
      await dialog.getByRole("button", { name: "Reintentar" }).click();
      await expectFailure(2);
      await dialog.getByRole("button", { name: "Cancelar" }).click();
      await expect(trigger).toBeFocused();
      await expectDraftKept(page);

      await trigger.click();
      await expectFailure(3);
      api.recover("preview");
      await dialog.getByRole("button", { name: "Reintentar" }).focus();
      await page.keyboard.press("Enter");
      await expect(dialog.getByRole("status")).toHaveText("1 presupuesto para copiar a 2026. Omitidos: 1.");
      // Pressing the key again must not reach the button that copies.
      await expect(dialog.getByRole("status")).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(confirm).toBeEnabled();
      await page.keyboard.press("Escape");
      await expectDraftKept(page);
      await expectNoDraftIn2025(page);
      expect(api.writes.map((write) => write.method)).toEqual(["DELETE"]);

      await trigger.click();
      await confirm.click();
      await expect(budgetCard(page, "Hogar")).toBeVisible();
      await expectDraftKept(page);
      expect(api.writes.slice(1)).toEqual([
        { method: "POST", path: "/budgets/copy-previous", year: null, body: { year: 2026, dry_run: false } },
      ]);
    });
  }
});

test("should count only the budgets of the current year on the dashboard", async ({ page }) => {
  const api = new FakeBudgetsApi([
    budgetRow(2025, "home", "90.00"),
    budgetRow(2026, "food", "200.00"),
    budgetRow(2027, "travel", "600.00", "annual"),
  ]);
  await api.install(page);
  await page.goto("/app");

  await expect(page.getByText("Definidos para 2026").locator("..")).toContainText("1");
  await expect(yearHeading(page, 2026)).toBeVisible();
  await expect(page.getByText("200,00 €")).toBeVisible();
  await expect(page.getByText("600,00 €")).toHaveCount(0);
  await expect(page.getByText("90,00 €")).toHaveCount(0);
});

test.describe("copying budgets from the previous year", () => {
  const source = [
    budgetRow(2026, "food", "200.00"),
    budgetRow(2026, "travel", "600.00", "annual"),
    budgetRow(2026, "home", "90.00"),
  ];

  function copyDialog(page: Page) {
    return page.getByRole("dialog", { name: "Copiar presupuestos de 2026 a 2027" });
  }

  test("should preview amounts and skipped categories and write nothing when cancelled", async ({ page }) => {
    // Home is already annual in 2027, so the monthly amount of 2026 is skipped too.
    const api = new FakeBudgetsApi([...source, budgetRow(2027, "home", "1500.00", "annual")]);
    await openBudgets(page, api, 2027);
    await page.getByRole("button", { name: "Copiar de 2026" }).click();

    const dialog = copyDialog(page);
    await expect(dialog.getByRole("status")).toHaveText("2 presupuestos para copiar a 2027. Omitidos: 1.");
    const toCopy = dialog.getByRole("region", { name: "Se copian" }).getByRole("listitem");
    await expect(toCopy).toHaveText([/Comida.*200,00\s€ al mes/, /Viajes.*600,00\s€ al año/]);
    const toSkip = dialog.getByRole("region", { name: "Se omiten" }).getByRole("listitem");
    await expect(toSkip).toHaveText([/Hogar.*90,00\s€ al mes/]);

    await dialog.getByRole("button", { name: "Cancelar" }).click();

    await expect(dialog).toHaveCount(0);
    await expect(budgetCard(page, "Comida")).toHaveCount(0);
    expect(api.writes).toEqual([]);
  });

  test("should copy only missing categories once and refresh the target year", async ({ page }) => {
    const api = new FakeBudgetsApi([...source, budgetRow(2027, "home", "1500.00", "annual")]);
    await openBudgets(page, api, 2027);
    await page.getByRole("button", { name: "Copiar de 2026" }).click();
    const release = api.hold("POST /budgets/copy-previous");
    await copyDialog(page).getByRole("button", { name: "Copiar 2 presupuestos" }).click();

    const pendingButton = copyDialog(page).getByRole("button", { name: "Copiando…" });
    await expect(pendingButton).toBeDisabled();
    await pendingButton.click({ force: true });
    await page.keyboard.press("Escape");
    await expect(copyDialog(page)).toBeVisible();
    release();

    await expect(copyDialog(page)).toHaveCount(0);
    await expect(page.getByText("Copiados a 2027: 2 presupuestos")).toBeVisible();
    await expect(budgetCard(page, "Comida")).toBeVisible();
    await expect(budgetCard(page, "Viajes")).toBeVisible();
    await expect(page.getByText("1500,00 €").first()).toBeVisible();
    expect(api.writes.map((write) => write.body)).toEqual([{ year: 2027, dry_run: false }]);
  });

  test("should ask for one preview per opening and ignore the answer to a closed one", async ({ page }) => {
    const api = new FakeBudgetsApi([...source]);
    await openBudgets(page, api, 2027);
    const trigger = page.getByRole("button", { name: "Copiar de 2026" });
    const status = copyDialog(page).getByRole("status");
    const confirm = copyDialog(page).getByRole("button", { name: /^Copiar \d/ });

    const answerClosed = api.hold("preview");
    await trigger.click();
    await expect.poll(() => api.previews).toEqual([2027]);
    await page.keyboard.press("Escape");
    await expect(copyDialog(page)).toHaveCount(0);

    const answerOpen = api.hold("preview");
    await trigger.click();
    await expect.poll(() => api.previews).toEqual([2027, 2027]);
    const lateAnswer = page.waitForResponse("**/budgets/copy-previous");
    answerClosed();
    await (await lateAnswer).finished();
    await expect(status).toHaveText("Cargando los presupuestos de 2026…");
    await expect(confirm).toHaveCount(0);

    answerOpen();
    await expect(status).toHaveText("3 presupuestos para copiar a 2027.");
    await expect(confirm).toBeEnabled();
    expect(api.previews).toEqual([2027, 2027]);
    expect(api.writes).toEqual([]);
  });

  test("should let the user retry a failed preview and a failed copy", async ({ page }) => {
    const api = new FakeBudgetsApi([...source]);
    api.fail("preview", "No disponible");
    await openBudgets(page, api, 2027);
    await page.getByRole("button", { name: "Ver importes de 2026" }).click();

    const dialog = copyDialog(page);
    await expect(dialog.getByRole("alert")).toHaveText("No disponible");
    api.recover("preview");
    await dialog.getByRole("button", { name: "Reintentar" }).click();

    api.fail("POST /budgets/copy-previous", "No se ha podido guardar");
    await dialog.getByRole("button", { name: "Copiar 3 presupuestos" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("No se ha podido guardar");

    api.recover("POST /budgets/copy-previous");
    await dialog.getByRole("button", { name: "Copiar 3 presupuestos" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(budgetCard(page, "Comida")).toBeVisible();
  });

  for (const status of [503, NO_ANSWER]) {
    test(`should never report as done a copy that ${status ? "gets a 503" : "gets no answer"}`, async ({ page }) => {
      const api = new FakeBudgetsApi([...source]);
      api.fail("POST /budgets/copy-previous", "", status);
      await openBudgets(page, api, 2027);
      await page.getByRole("button", { name: "Copiar de 2026" }).click();
      await copyDialog(page).getByRole("button", { name: "Copiar 3 presupuestos" }).click();

      // Failed writes keep using the error screen of the whole app.
      await expect(errorScreen(page)).toBeVisible();
      await expect(page.getByText(/Copiados a 2027/)).toHaveCount(0);
      expect(api.writes).toHaveLength(1);
    });
  }

  test("should offer no copy when the previous year has nothing", async ({ page }) => {
    const api = new FakeBudgetsApi([]);
    await openBudgets(page, api, 2027);
    await page.getByRole("button", { name: "Copiar de 2026" }).click();

    await expect(copyDialog(page).getByRole("status")).toHaveText("En 2026 no hay presupuestos que copiar.");
    await expect(copyDialog(page).getByRole("button", { name: /^Copiar/ })).toHaveCount(0);
  });

  test("should fit a narrow screen and work with the keyboard", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 640 });
    const api = new FakeBudgetsApi([...source]);
    await openBudgets(page, api, 2027);
    const trigger = page.getByRole("button", { name: "Copiar de 2026" });
    await trigger.focus();
    await page.keyboard.press("Enter");

    const confirm = copyDialog(page).getByRole("button", { name: "Copiar 3 presupuestos" });
    await expect(confirm).toBeInViewport({ ratio: 1 });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);

    await page.keyboard.press("Escape");
    await expect(copyDialog(page)).toHaveCount(0);
    await expect(trigger).toBeFocused();
    expect(api.writes).toEqual([]);
  });
});
