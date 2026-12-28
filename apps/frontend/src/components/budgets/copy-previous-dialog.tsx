"use client";

import { useEffect, useRef, useState } from "react";

import { AmountValue } from "@/components/amount-value";
import { Modal } from "@/components/ui/modal";
import {
  confirmCopyPrevious,
  formatBudgetCount,
  previewCopyPrevious,
  type BudgetCopyItem,
  type BudgetCopyResponse,
} from "@/lib/budgets";
import type { Category } from "@/lib/types";

type CopyState =
  | { step: "loading" }
  | { step: "failed"; message: string }
  | { step: "ready"; preview: BudgetCopyResponse; error: string | null }
  | { step: "copying"; preview: BudgetCopyResponse };

type PreviewRequest = { year: number; attempt: number; response: Promise<BudgetCopyResponse> };

export function CopyPreviousDialog({
  year,
  categoryMap,
  onClose,
  onCopied,
}: {
  year: number;
  categoryMap: Map<string, Category>;
  onClose: () => void;
  onCopied: (result: BudgetCopyResponse) => void;
}) {
  const [state, setState] = useState<CopyState>({ step: "loading" });
  const [attempt, setAttempt] = useState(0);
  const statusRef = useRef<HTMLParagraphElement>(null);
  const previewRequestRef = useRef<PreviewRequest | null>(null);
  const sourceYear = year - 1;

  useEffect(() => {
    let isCurrent = true;
    let request = previewRequestRef.current;

    // React can run an effect again without a new opening or retry (StrictMode does on
    // mount): the request already sent is reused instead of sending another one.
    if (!request || request.year !== year || request.attempt !== attempt) {
      request = { year, attempt, response: previewCopyPrevious(year) };
      previewRequestRef.current = request;
    }

    request.response.then(
      (preview) => {
        if (isCurrent) setState({ step: "ready", preview, error: null });
      },
      (requestError: unknown) => {
        if (isCurrent) {
          setState({
            step: "failed",
            message: getMessage(requestError, `No se pudieron cargar los presupuestos de ${sourceYear}`),
          });
        }
      },
    );

    return () => {
      isCurrent = false;
    };
  }, [year, sourceYear, attempt]);

  const items = state.step === "ready" || state.step === "copying" ? state.preview.items : [];
  const toCopy = items.filter((item) => item.status === "copy");
  const toSkip = items.filter((item) => item.status === "skip");
  const isBusy = state.step === "loading" || state.step === "copying";
  const errorMessage = state.step === "failed" ? state.message : state.step === "ready" ? state.error : null;
  const hasPrimaryAction = isBusy || state.step === "failed" || toCopy.length > 0;

  function handleRetry() {
    // The same button copies once the preview arrives: a repeated key press must not reach it.
    statusRef.current?.focus();
    setState({ step: "loading" });
    setAttempt((current) => current + 1);
  }

  async function handleConfirm(preview: BudgetCopyResponse) {
    setState({ step: "copying", preview });
    try {
      onCopied(await confirmCopyPrevious(year));
    } catch (requestError) {
      setState({
        step: "ready",
        preview,
        error: getMessage(requestError, "No se pudieron copiar los presupuestos"),
      });
    }
  }

  function handlePrimaryAction() {
    if (state.step === "failed") handleRetry();
    if (state.step === "ready") void handleConfirm(state.preview);
  }

  function handleClose() {
    // Once the copy is being written there is nothing left to cancel.
    if (state.step !== "copying") onClose();
  }

  return (
    <Modal
      open
      onClose={handleClose}
      title={`Copiar presupuestos de ${sourceYear} a ${year}`}
      description={`Revisa los importes antes de copiar. Los presupuestos de ${sourceYear} no cambian.`}
    >
      <div className="space-y-5">
        <p ref={statusRef} role="status" tabIndex={-1} className="text-sm text-[var(--app-ink)]">
          {getStatusText(state, toCopy.length, toSkip.length, year, sourceYear)}
        </p>

        {toCopy.length ? (
          <CopyList title="Se copian" items={toCopy} categoryMap={categoryMap} />
        ) : null}
        {toSkip.length ? (
          <CopyList
            title="Se omiten"
            description={`Estas categorías ya tienen presupuesto en ${year} y se quedan como están. El importe es el de ${sourceYear}.`}
            items={toSkip}
            categoryMap={categoryMap}
            muted
          />
        ) : null}

        <div className="sticky bottom-0 -mx-6 -mb-5 space-y-3 border-t border-[var(--app-border)] bg-[var(--app-panel)] px-6 py-4">
          {errorMessage ? (
            <p role="alert" className="text-sm text-[var(--app-danger)]">{errorMessage}</p>
          ) : null}
          <div className="flex flex-col-reverse gap-2.5 sm:flex-row sm:justify-end">
            <button
              type="button"
              onClick={handleClose}
              aria-disabled={state.step === "copying"}
              className="rounded-xl border border-[var(--app-border)] bg-[var(--app-panel)] px-4 py-2.5 text-sm font-medium text-[var(--app-ink)] transition-all hover:bg-[var(--app-muted-surface)] aria-disabled:cursor-not-allowed aria-disabled:opacity-60"
            >
              {hasPrimaryAction ? "Cancelar" : "Volver"}
            </button>
            {hasPrimaryAction ? (
              <button
                type="button"
                onClick={handlePrimaryAction}
                aria-disabled={isBusy}
                className="rounded-xl bg-[var(--app-accent)] px-4 py-2.5 text-sm font-semibold text-white transition-all hover:brightness-110 aria-disabled:cursor-not-allowed aria-disabled:opacity-60"
              >
                {getPrimaryLabel(state, toCopy.length)}
              </button>
            ) : null}
          </div>
        </div>
      </div>
    </Modal>
  );
}

function CopyList({
  title,
  description,
  items,
  categoryMap,
  muted = false,
}: {
  title: string;
  description?: string;
  items: BudgetCopyItem[];
  categoryMap: Map<string, Category>;
  muted?: boolean;
}) {
  return (
    <section aria-label={title}>
      <h3 className="text-sm font-semibold text-[var(--app-ink)]">
        {title} ({items.length})
      </h3>
      {description ? <p className="mt-1 text-sm text-[var(--app-muted)]">{description}</p> : null}
      <ul className="mt-2 divide-y divide-[var(--app-border)]">
        {items.map((item) => (
          <li
            key={`${item.category_id}-${item.period_type}`}
            className="flex items-baseline justify-between gap-4 py-2.5 text-sm"
          >
            <span className={`min-w-0 break-words ${muted ? "text-[var(--app-muted)]" : "text-[var(--app-ink)]"}`}>
              {categoryMap.get(item.category_id)?.name ?? "Categoría"}
            </span>
            <span className="shrink-0 text-right tabular-nums text-[var(--app-muted)]">
              <AmountValue
                amount={item.amount}
                currency={item.currency}
                className={muted ? "!text-[var(--app-muted)]" : "!text-[var(--app-ink)]"}
              />{" "}
              {item.period_type === "annual" ? "al año" : "al mes"}
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function getStatusText(
  state: CopyState,
  copyCount: number,
  skipCount: number,
  year: number,
  sourceYear: number,
): string {
  switch (state.step) {
    case "loading":
      return `Cargando los presupuestos de ${sourceYear}…`;
    case "failed":
      return "No hay vista previa. No se ha copiado nada.";
    case "copying":
      return `Copiando ${formatBudgetCount(copyCount)} a ${year}…`;
    case "ready":
      if (copyCount === 0 && skipCount === 0) {
        return `En ${sourceYear} no hay presupuestos que copiar.`;
      }
      if (copyCount === 0) {
        return `No queda nada por copiar: ${year} ya tiene presupuesto en todas las categorías de ${sourceYear}.`;
      }
      return `${formatBudgetCount(copyCount)} para copiar a ${year}.${skipCount ? ` Omitidos: ${skipCount}.` : ""}`;
  }
}

function getPrimaryLabel(state: CopyState, copyCount: number): string {
  switch (state.step) {
    case "loading":
      return "Copiar presupuestos";
    case "failed":
      return "Reintentar";
    case "copying":
      return "Copiando…";
    case "ready":
      return `Copiar ${formatBudgetCount(copyCount)}`;
  }
}

function getMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}
