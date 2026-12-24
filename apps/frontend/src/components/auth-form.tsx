"use client";

import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Eye, EyeOff, LockKeyhole, Sparkles } from "lucide-react";

import { useAuth } from "@/components/auth-provider";
import { BrandLogo } from "@/components/brand-logo";
import { apiRequest } from "@/lib/api";
import type { AuthConfigRead } from "@/lib/types";

type Mode = "login" | "register";

export function AuthForm({ mode }: { mode: Mode }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const next = searchParams.get("next");
  const { clearError, error, login, register, status } = useAuth();
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [registrationEnabled, setRegistrationEnabled] = useState(false);

  const isLogin = mode === "login";
  const demoLoginEnabled = process.env.NEXT_PUBLIC_ENABLE_DEMO_LOGIN === "true";
  const registrationClosed = !registrationEnabled;

  useEffect(() => {
    let active = true;
    void apiRequest<AuthConfigRead>("/auth/config")
      .then((config) => {
        if (active) setRegistrationEnabled(config.registration_enabled);
      })
      .catch(() => {
        // Keep registration closed if its status cannot be fetched.
      });
    return () => {
      active = false;
    };
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!isLogin && registrationClosed) return;
    setIsSubmitting(true);
    clearError();

    try {
      if (mode === "login") {
        await login({ email, password });
      } else {
        await register({ email, name, password });
      }
      router.replace(next && /^\/app(?:[/?#]|$)/.test(next) ? next : "/app");
    } catch {
      // Error state is handled in the provider.
    } finally {
      setIsSubmitting(false);
    }
  }

  async function handleDemoLogin() {
    setIsSubmitting(true);
    clearError();

    try {
      await login({
        email: "demo@finance-foundation.app",
        password: "Demo12345",
      });
      router.replace("/app");
    } catch {
      // Error state is handled in the provider.
    } finally {
      setIsSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-[100svh] items-center justify-center bg-[var(--background)] px-4 py-6 sm:p-4">
      <div className="w-full max-w-md animate-scaleIn">
        <div className="rounded-2xl border border-[var(--app-border)] bg-[var(--app-panel)] shadow-[var(--app-shadow-elevated)]">
          <div className="space-y-1.5 px-6 pt-8 text-center">
            <div className="mb-5 flex justify-center">
              <BrandLogo />
            </div>
            <h1 className="text-2xl font-bold tracking-tight">{isLogin ? "Bienvenido de nuevo" : "Crea tu cuenta"}</h1>
            <p className="text-sm text-[var(--app-muted)]">
              {isLogin
                ? "Inicia sesión para continuar en tu espacio financiero."
                : "Registra tu usuario para empezar a gestionar tus finanzas."}
            </p>
          </div>

          <form className="space-y-4 px-6 py-6" onSubmit={handleSubmit}>
            {!isLogin && registrationClosed ? (
              <p role="alert" className="text-sm text-[var(--app-muted)]">
                El registro de nuevas cuentas está desactivado en esta instancia.
              </p>
            ) : null}

            {mode === "register" ? (
              <label className="block space-y-2">
                <span className="block text-sm font-medium">Nombre</span>
                <input
                  required
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  className="w-full rounded-xl border border-[var(--app-border)] bg-[var(--app-panel-strong)] px-4 py-2.5 outline-none transition-all focus:border-[var(--app-accent)] focus:shadow-[0_0_0_3px_var(--app-accent-soft)]"
                  placeholder="Tu nombre"
                />
              </label>
            ) : null}

            <label className="block space-y-2">
              <span className="block text-sm font-medium">Email</span>
              <input
                required
                type="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                className="w-full rounded-xl border border-[var(--app-border)] bg-[var(--app-panel-strong)] px-4 py-2.5 outline-none transition-all focus:border-[var(--app-accent)] focus:shadow-[0_0_0_3px_var(--app-accent-soft)]"
                placeholder="you@example.com"
              />
            </label>

            <label className="block space-y-2">
              <div className="flex items-center justify-between">
                <span className="block text-sm font-medium">Contraseña</span>
                {isLogin ? (
                  <span className="text-xs text-[var(--app-muted)]">Sesión por cookie</span>
                ) : null}
              </div>
              <div className="relative">
                <input
                  required
                  type={showPassword ? "text" : "password"}
                  minLength={8}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  className="w-full rounded-xl border border-[var(--app-border)] bg-[var(--app-panel-strong)] px-4 py-2.5 pr-10 outline-none transition-all focus:border-[var(--app-accent)] focus:shadow-[0_0_0_3px_var(--app-accent-soft)]"
                  placeholder={isLogin ? "••••••••" : "Mínimo 8 caracteres"}
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((current) => !current)}
                  className="absolute right-3 top-1/2 -translate-y-1/2 rounded-lg p-0.5 text-[var(--app-muted)] transition-colors hover:text-[var(--app-ink)]"
                  aria-label={showPassword ? "Ocultar contraseña" : "Mostrar contraseña"}
                >
                  {showPassword ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
                </button>
              </div>
            </label>

            {error ? (
              <div className="rounded-xl bg-[var(--app-danger-soft)] px-4 py-3 text-sm text-[var(--app-danger)]">
                {error}
              </div>
            ) : null}

            <button
              type="submit"
              disabled={isSubmitting || status === "loading" || (!isLogin && registrationClosed)}
              className="inline-flex w-full items-center justify-center rounded-xl bg-[var(--app-accent)] px-4 py-2.5 text-sm font-semibold text-white transition-all hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {isSubmitting ? "Enviando..." : isLogin ? "Entrar" : "Crear cuenta"}
            </button>

            <p
              className={`text-center text-sm text-[var(--app-muted)] ${isLogin && registrationClosed ? "hidden" : ""}`}
            >
              {isLogin ? "¿No tienes cuenta?" : "¿Ya tienes cuenta?"}{" "}
              <Link
                href={isLogin ? "/register" : "/login"}
                className="font-semibold text-[var(--app-accent)] hover:underline"
              >
                {isLogin ? "Crea una ahora" : "Inicia sesión"}
              </Link>
            </p>
          </form>

          {isLogin && demoLoginEnabled ? (
            <div className="px-6 pb-6">
              <div className="relative">
                <div className="absolute inset-0 flex items-center">
                  <span className="w-full border-t border-[var(--app-border)]" />
                </div>
                <div className="relative flex justify-center text-xs uppercase">
                  <span className="bg-[var(--app-panel)] px-2 text-[var(--app-muted)]">O pruébala</span>
                </div>
              </div>

              <button
                type="button"
                onClick={handleDemoLogin}
                disabled={isSubmitting || status === "loading"}
                className="mt-4 inline-flex w-full items-center justify-center gap-2 rounded-xl border border-[var(--app-border)] bg-[var(--app-panel)] px-4 py-2.5 text-sm font-medium transition-all hover:bg-[var(--app-muted-surface)] disabled:cursor-not-allowed disabled:opacity-60"
              >
                <Sparkles className={`h-4 w-4 ${isSubmitting ? "animate-spin" : "text-amber-500"}`} />
                {isSubmitting ? "Entrando..." : "Probar modo demo"}
              </button>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
