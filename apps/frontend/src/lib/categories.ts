import { fetchStablePages } from "@/lib/pagination";
import type { Category, CategoryType } from "@/lib/types";

const CATEGORY_TYPES: CategoryType[] = ["income", "expense", "transfer"];

/** Names are unique within a type, so this order has no ties and can be paged safely. */
export function categoriesPath(type: CategoryType): string {
  return `/categories?category_type=${type}&sort_by=name&sort_order=asc`;
}

export async function fetchAllCategories(): Promise<Category[]> {
  const byType = await Promise.all(CATEGORY_TYPES.map((type) => fetchStablePages<Category>(categoriesPath(type))));
  return byType.flat();
}
