import { useLocation } from "react-router-dom";
import {
  ArrowRight,
  CheckCircle2,
  KeyRound,
} from "lucide-react";
import { useBrandLogo } from "@/lib/branding";

/**
 * Login page.
 *
 * Full dark canvas. Below 1080px: centered card only. At 1080px+: brand +
 * card as one centered composition (max ~1320px, gap ~5rem) — never pinned
 * to opposite bezels on ultrawide.
 *
 * The brand logo follows Admin → Appearance: the effective vertical logo
 * (falls back to the horizontal upload) replaces the fast2.dev artwork.
 * The slot stays invisible until ``/api/branding`` settles so the default
 * logo never flashes before a custom one.
 */
export function Login() {
  const location = useLocation();
  const brand = useBrandLogo("vertical");
  const from = (location.state as { from?: { pathname?: string } } | null)
    ?.from?.pathname;

  const startLogin = () => {
    const next = from ? `?next=${encodeURIComponent(from)}` : "";
    window.location.href = `/api/auth/login${next}`;
  };

  return (
    <div className="relative min-h-screen w-full overflow-hidden bg-[#0A0A0E] text-white">
      {/* Brand atmosphere — full viewport, stays dark */}
      <div
        aria-hidden
        className="pointer-events-none absolute left-1/2 top-[42%] h-[720px] w-[720px] -translate-x-1/2 -translate-y-1/2 rounded-full opacity-70 min-[1080px]:left-[42%] min-[1080px]:opacity-80"
        style={{
          background:
            "radial-gradient(circle, rgba(248,131,47,0.42) 0%, rgba(216,95,24,0.16) 35%, transparent 65%)",
          filter: "blur(80px)",
        }}
      />
      <div
        aria-hidden
        className="pointer-events-none absolute -bottom-40 left-1/2 h-[400px] w-[640px] -translate-x-1/2 rounded-full opacity-40 min-[1080px]:left-[38%] min-[1080px]:opacity-45"
        style={{
          background:
            "radial-gradient(circle, rgba(201,33,37,0.42) 0%, transparent 70%)",
          filter: "blur(60px)",
        }}
      />
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 opacity-[0.055]"
        style={{
          backgroundImage:
            "linear-gradient(to right, white 1px, transparent 1px), linear-gradient(to bottom, white 1px, transparent 1px)",
          backgroundSize: "72px 72px",
          maskImage:
            "radial-gradient(ellipse 55% 60% at 50% 48%, black 0%, transparent 72%)",
          WebkitMaskImage:
            "radial-gradient(ellipse 55% 60% at 50% 48%, black 0%, transparent 72%)",
        }}
      />

      {/* Stage: centers a bounded brand+card group on the dark canvas */}
      <div className="relative z-10 flex min-h-screen items-center justify-center px-5 py-12 sm:px-8">
        <div className="flex w-full max-w-md flex-col items-center min-[1080px]:max-w-[1320px] min-[1080px]:flex-row min-[1080px]:items-center min-[1080px]:justify-center min-[1080px]:gap-24 min-[1080px]:px-6">
          {/* Brand — only ≥1080px; never squeezed into the md–1079 band */}
          <div className="relative hidden min-w-0 min-[1080px]:block">
            <div className="relative max-w-lg">
              <div
                aria-hidden
                className="pointer-events-none absolute -left-16 -top-10 h-[420px] w-[420px] rounded-full opacity-70 blur-3xl"
                style={{
                  background:
                    "radial-gradient(circle, rgba(248,131,47,0.5) 0%, rgba(201,33,37,0.22) 45%, transparent 70%)",
                }}
              />
              {brand.url ? (
                <img
                  src={brand.url}
                  alt="Company logo"
                  className="relative h-[min(48vh,360px)] w-auto max-w-[min(40vw,480px)] object-contain"
                  style={{ filter: "drop-shadow(0 24px 48px rgba(0,0,0,0.45))" }}
                />
              ) : (
                <img
                  src="/logo-vertical-dark.png"
                  alt=""
                  className={
                    brand.ready
                      ? "relative h-[min(48vh,360px)] w-auto"
                      : "invisible relative h-[min(48vh,360px)] w-auto"
                  }
                  style={{
                    filter:
                      "drop-shadow(0 36px 72px rgba(248,131,47,0.4)) drop-shadow(0 8px 20px rgba(201,33,37,0.28))",
                  }}
                />
              )}
              <h1 className="relative mt-10 max-w-md text-2xl font-semibold leading-tight tracking-tight xl:text-3xl">
                From raw source to{" "}
                <span
                  style={{
                    background:
                      "linear-gradient(95deg, #F8832F 0%, #D85F18 50%, #C92125 100%)",
                    WebkitBackgroundClip: "text",
                    WebkitTextFillColor: "transparent",
                    backgroundClip: "text",
                  }}
                >
                  trusted insight
                </span>
                <br />
                in one workspace.
              </h1>
              <p className="relative mt-4 max-w-sm text-sm leading-relaxed text-white/50">
                Projects, runs, quality, and catalog — one place to build and
                trust your data.
              </p>
            </div>
          </div>

          {/* Login card */}
          <div className="w-full max-w-md shrink-0">
            <header className="mb-8 min-[1080px]:hidden">
              {brand.url ? (
                <img
                  src={brand.url}
                  alt="Company logo"
                  className="h-16 w-auto max-w-[240px] object-contain"
                />
              ) : (
                <span
                  className={
                    brand.ready
                      ? "font-display text-sm tracking-tight"
                      : "invisible font-display text-sm tracking-tight"
                  }
                >
                  fast2<span style={{ color: "#F8832F" }}>.</span>
                  <span>dev</span>
                </span>
              )}
            </header>

            <div
              className="relative w-full rounded-2xl bg-white px-7 py-9 text-[#0A0A0E] sm:px-9 sm:py-10"
              style={{
                boxShadow:
                  "0 28px 64px -16px rgba(0,0,0,0.65), 0 12px 28px -10px rgba(0,0,0,0.45), 0 0 0 1px rgba(255,255,255,0.06)",
              }}
            >
              <div className="f2-fade-up f2-fade-up-1">
                <span className="inline-flex items-center gap-2 rounded-full border border-black/10 bg-black/[0.03] px-3 py-1 text-[10px] font-semibold uppercase tracking-[0.18em] text-black/50">
                  <span
                    className="h-1.5 w-1.5 animate-pulse rounded-full"
                    style={{
                      background: "#F8832F",
                      boxShadow: "0 0 6px #F8832F",
                    }}
                  />
                  All systems operational
                </span>
              </div>

              <h2 className="f2-fade-up f2-fade-up-2 mt-6 text-3xl font-semibold leading-tight tracking-tight">
                Welcome back.
              </h2>
              <p className="f2-fade-up f2-fade-up-3 mt-2 text-sm leading-relaxed text-black/55">
                Sign in to your data workspace. One identity for projects,
                runs, quality and catalog.
              </p>

              <div className="f2-fade-up f2-fade-up-4 mt-8">
                <button
                  type="button"
                  onClick={startLogin}
                  className="group relative inline-flex h-12 w-full items-center justify-center gap-2.5 overflow-hidden rounded-md text-[14px] font-semibold text-white transition-transform duration-300 hover:-translate-y-0.5 active:translate-y-0"
                  style={{
                    background:
                      "linear-gradient(95deg, #F8832F 0%, #D85F18 50%, #C92125 100%)",
                    boxShadow:
                      "0 14px 34px -10px rgba(216,95,24,0.55), inset 0 1px 0 rgba(255,255,255,0.18)",
                  }}
                >
                  <span
                    aria-hidden
                    className="pointer-events-none absolute inset-0 opacity-0 transition-opacity duration-300 group-hover:opacity-100"
                    style={{
                      background:
                        "linear-gradient(100deg, transparent 30%, rgba(255,255,255,0.32) 50%, transparent 70%)",
                      backgroundSize: "220% 100%",
                      backgroundPosition: "-120% 50%",
                      animation: "f2-shimmer 2.4s ease-in-out infinite",
                    }}
                  />
                  <KeyRound className="relative h-4 w-4" />
                  <span className="relative">Log In</span>
                  <ArrowRight className="relative h-4 w-4 transition-transform duration-300 group-hover:translate-x-1" />
                </button>
              </div>

              <ul className="f2-fade-up f2-fade-up-5 mt-8 space-y-2.5 text-[13px] text-black/55">
                <li className="flex items-start gap-2.5">
                  <CheckCircle2
                    className="mt-0.5 h-4 w-4 shrink-0"
                    style={{ color: "#F8832F" }}
                  />
                  <span>
                    One sign-in for the whole platform — projects, runs,
                    quality, and catalog.
                  </span>
                </li>
                <li className="flex items-start gap-2.5">
                  <CheckCircle2
                    className="mt-0.5 h-4 w-4 shrink-0"
                    style={{ color: "#F8832F" }}
                  />
                  <span>
                    Sign out and your session is gone — nothing stored on
                    this device.
                  </span>
                </li>
              </ul>

              <p className="f2-fade-up f2-fade-up-6 mt-8 text-center text-xs text-black/45">
                Trouble signing in?{" "}
                <a
                  href="mailto:support@fast2.dev"
                  className="font-medium hover:underline"
                  style={{ color: "#D85F18" }}
                >
                  Contact your platform admin
                </a>
                .
              </p>

              <div className="mt-8 flex items-center justify-between border-t border-black/10 pt-4 text-[11px] text-black/40">
                <span>© fast2.dev</span>
                <span>Build dev - v1.0.0</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
