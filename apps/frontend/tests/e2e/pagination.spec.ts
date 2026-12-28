import { expect, test } from "@playwright/test";

import { fetchAllPages, fetchStablePages } from "@/lib/pagination";

// No browser here: only the network is replaced, with synthetic rows.

type Row = { id: string; amount: number };

type Change = (rows: Row[]) => Row[];

function row(position: number, amount = 1): Row {
  return { id: `row-${position}`, amount };
}

function rowsOf(count: number): Row[] {
  return Array.from({ length: count }, (_, position) => row(position));
}

function totalOf(rows: Row[]): number {
  return rows.reduce((total, current) => total + current.amount, 0);
}

/** Serves `rows` like the API and applies `changes[n]` just before answering request n (from 1). */
function serve(rows: Row[], changes: Record<number, Change> = {}) {
  const server = { rows, requests: 0 };

  globalThis.fetch = async (input) => {
    server.requests += 1;
    server.rows = changes[server.requests]?.(server.rows) ?? server.rows;
    const params = new URL(String(input)).searchParams;
    const limit = Number(params.get("limit"));
    const offset = Number(params.get("offset"));
    if (limit > 100) {
      return Response.json({ detail: "Invalid page" }, { status: 422 });
    }
    return Response.json({
      items: server.rows.slice(offset, offset + limit),
      total: server.rows.length,
      limit,
      offset,
    });
  };

  return server;
}

const originalFetch = globalThis.fetch;

test.afterEach(() => {
  globalThis.fetch = originalFetch;
});

const removeFirstAndAppend: Change = (rows) => [...rows.slice(1), row(101, 50)];

const CHANGES_WITH_THE_SAME_TOTAL: { name: string; change: Change }[] = [
  { name: "the first row is deleted and another appended", change: removeFirstAndAppend },
  { name: "the last row moves to the front", change: (rows) => [rows[100], ...rows.slice(0, 100)] },
  { name: "the first row moves to the end", change: (rows) => [...rows.slice(1), rows[0]] },
  { name: "two rows swap across pages", change: (rows) => rows.map((current, index) => (index === 5 ? rows[100] : index === 100 ? rows[5] : current)) },
  { name: "two rows swap inside the first page", change: (rows) => [rows[1], rows[0], ...rows.slice(2)] },
  { name: "a row of the first page is replaced", change: (rows) => [row(500, 9), ...rows.slice(1)] },
  { name: "an amount moves between pages", change: (rows) => rows.map((current, index) => (index === 0 ? { ...current, amount: 5 } : index === 100 ? { ...current, amount: 700 } : current)) },
];

test.describe("fetchStablePages should", () => {
  for (const [count, requests] of [[0, 1], [1, 1], [100, 1], [101, 3], [250, 5]]) {
    test(`read ${count} rows in ${requests} requests`, async () => {
      const server = serve(rowsOf(count));

      expect(await fetchStablePages<Row>("/rows?year=2026")).toEqual(rowsOf(count));
      expect(server.requests).toBe(requests);
    });
  }

  test("include row 100 and exclude the deleted one when the total stays at 101", async () => {
    const rows = [...rowsOf(100), row(100, 777)];
    serve(rows, { 2: removeFirstAndAppend });

    const read = await fetchStablePages<Row>("/rows?year=2026");

    expect(read).toHaveLength(101);
    expect(read).toContainEqual(row(100, 777));
    expect(read.map(({ id }) => id)).not.toContain("row-0");
    expect(totalOf(read)).toBe(99 + 777 + 50);
  });

  for (const { name, change } of CHANGES_WITH_THE_SAME_TOTAL) {
    // Before the second page and before the first one is confirmed.
    for (const request of [2, 3]) {
      test(`return the current list when ${name} before request ${request}`, async () => {
        const server = serve(rowsOf(101), { [request]: change });

        expect(await fetchStablePages<Row>("/rows?year=2026")).toEqual(server.rows);
      });
    }
  }

  test("reject after a bounded number of requests when the list never settles", async () => {
    const increaseFirst: Change = ([first, ...rest]) => [{ ...first, amount: first.amount + 1 }, ...rest];
    const server = serve(rowsOf(101), Object.fromEntries(Array.from({ length: 50 }, (_, index) => [index + 1, increaseFirst])));

    await expect(fetchStablePages<Row>("/rows?year=2026")).rejects.toThrow("Los datos han cambiado durante la carga");
    expect(server.requests).toBe(9);
  });
});

test.describe("fetchAllPages should", () => {
  test("read each page once", async () => {
    const server = serve(rowsOf(250));

    expect(await fetchAllPages<Row>("/rows?year=2026")).toEqual(rowsOf(250));
    expect(server.requests).toBe(3);
  });

  test("notice rows pushed across a page edge while the total stays the same", async () => {
    const server = serve(rowsOf(101), { 2: removeFirstAndAppend });

    expect(await fetchAllPages<Row>("/rows?year=2026")).toEqual(server.rows);
  });
});
