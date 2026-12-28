import { apiRequest } from "@/lib/api";
import type { PaginatedResponse } from "@/lib/types";

/**
 * Complete reads of lists the API serves in pages.
 *
 * The API has no snapshot across requests, so a write between two pages can shift
 * rows. Both functions detect that and start again, a few times at most; they
 * resolve with a whole list or reject, never with part of one. Neither covers other
 * lists read at the same time, nor changes made after the read.
 *
 * `path` needs a query whose order has no ties between rows.
 */
const PAGE_LIMIT = 100;
const MAX_ATTEMPTS = 3;

type Row = { id: string };

type Page<T> = { offset: number; total: number; items: T[] };

/** See `handlesFatalErrors` in `apiRequest`. */
type ReadOptions = { handlesFatalErrors?: boolean };

/**
 * One pass, for lists that are only displayed. Each page repeats the last row of the
 * previous one, so rows pushed across that edge are noticed. A change that leaves the
 * edge in place, inside a page already read, is not.
 */
export function fetchAllPages<T extends Row>(path: string, options?: ReadOptions): Promise<T[]> {
  return retryWhileChanging(() => readPages<T>(path, options));
}

/**
 * For lists that feed amounts. Once the last page is in, the earlier ones are read
 * again and must be identical in order and content: then all of them were true at the
 * same moment, the one when the last page was read. The exception is a change undone
 * exactly between both reads. A list that fits in one page still takes one request;
 * one of n pages takes 2n - 1.
 */
export function fetchStablePages<T extends Row>(path: string, options?: ReadOptions): Promise<T[]> {
  return retryWhileChanging(async () => {
    const pages = await readPages<T>(path, options);
    return pages && (await areUnchanged(path, pages.slice(0, -1), options)) ? pages : null;
  });
}

async function retryWhileChanging<T>(read: () => Promise<Page<T>[] | null>): Promise<T[]> {
  for (let attempt = 0; attempt < MAX_ATTEMPTS; attempt += 1) {
    const pages = await read();
    if (pages) {
      return joinPages(pages);
    }
  }

  throw new Error("Los datos han cambiado durante la carga. Vuelve a intentarlo");
}

/** Every page in order, or null when they do not fit together. */
async function readPages<T extends Row>(path: string, options?: ReadOptions): Promise<Page<T>[] | null> {
  let page = await readPage<T>(path, 0, options);
  const pages = [page];

  while (page.offset + page.items.length !== page.total) {
    if (page.items.length !== PAGE_LIMIT) {
      return null;
    }

    const next: Page<T> = await readPage<T>(path, page.offset + PAGE_LIMIT - 1, options);
    if (next.total !== page.total || !isSame(next.items[0], page.items[PAGE_LIMIT - 1])) {
      return null;
    }

    pages.push(next);
    page = next;
  }

  const ids = new Set(joinPages(pages).map((row) => row.id));
  return ids.size === page.total ? pages : null;
}

async function areUnchanged<T>(path: string, pages: Page<T>[], options?: ReadOptions): Promise<boolean> {
  const current = await Promise.all(pages.map((page) => readPage<T>(path, page.offset, options)));
  return isSame(current, pages);
}

async function readPage<T>(path: string, offset: number, options?: ReadOptions): Promise<Page<T>> {
  const { total, items } = await apiRequest<PaginatedResponse<T>>(
    `${path}&limit=${PAGE_LIMIT}&offset=${offset}`,
    options,
  );
  return { offset, total, items };
}

function joinPages<T>(pages: Page<T>[]): T[] {
  return pages.flatMap((page, index) => (index === 0 ? page.items : page.items.slice(1)));
}

function isSame(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}
