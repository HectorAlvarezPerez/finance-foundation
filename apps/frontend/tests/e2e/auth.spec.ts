import { expect, type Page, test } from "@playwright/test";

import { loginWithDemo, registerUser } from "./helpers";

const draftKeys = ["transactions-import-preview-v1", "transactions-import-dialog-v1"];

async function storeImportDrafts(page: Page) {
  await page.evaluate((keys) => {
    for (const key of keys) sessionStorage.setItem(key, "pending");
  }, draftKeys);
}

async function expectImportDraftsCleared(page: Page) {
  const values = await page.evaluate((keys) => keys.map((key) => sessionStorage.getItem(key)), draftKeys);
  expect(values).toEqual([null, null]);
}

test.describe("Auth flows", () => {
  test("permite iniciar sesión con el modo demo", async ({ page }) => {
    await loginWithDemo(page);
  });

  test("should clear import drafts and allow login again when the user signs out", async ({ page }) => {
    const suffix = Date.now().toString();
    const { email } = await registerUser(page, `login-${suffix}`);
    await storeImportDrafts(page);
    await page.getByRole("button", { name: "Cerrar sesión" }).click();
    await page.waitForURL("**/login*", { timeout: 15000 });

    await expectImportDraftsCleared(page);
    await page.getByLabel("Email").fill(email);
    await page.getByPlaceholder("••••••••").fill("Playwright123");
    await page.getByRole("button", { name: "Entrar" }).click();

    await page.waitForURL("**/app", { timeout: 15000 });
    await expect(page.getByRole("heading", { name: "Resumen general" })).toBeVisible();
  });

  test("should clear import drafts when the user deletes their account", async ({ page }) => {
    await registerUser(page, `delete-${Date.now()}`);

    await page.goto("/app/settings");
    await expect(page.getByRole("heading", { name: "Preferencias" })).toBeVisible();

    await storeImportDrafts(page);
    await page.getByRole("button", { name: "Eliminar cuenta" }).first().click();
    await page.getByRole("dialog", { name: "Eliminar cuenta" }).getByRole("button", { name: "Eliminar cuenta" }).click();

    await page.waitForURL("**/login*", { timeout: 15000 });
    await expect(page.getByRole("heading", { name: "Bienvenido de nuevo" })).toBeVisible();
    await expectImportDraftsCleared(page);
  });
});
