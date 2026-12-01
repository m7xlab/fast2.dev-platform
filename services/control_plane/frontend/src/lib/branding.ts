import { useQuery } from "@tanstack/react-query";
import { api, ApiError, tokens } from "@/lib/api";

/**
 * Custom branding (Admin → Appearance).
 *
 * ``GET /api/branding`` is public (the login page renders pre-auth) and
 * already applies the slot fallback server-side: ``effective.vertical``
 * points at the horizontal logo when only that one was uploaded, and
 * vice versa. ``null`` means "render the bundled fast2.dev logo".
 *
 * Effective URLs carry ``?v=<content hash>`` so a new upload is a new
 * cache key. Writes return the fresh state, which callers push into the
 * query cache via ``setQueryData(BRANDING_QUERY_KEY, …)`` so the header
 * and login page update without a reload.
 */

export type LogoSlot = "vertical" | "horizontal";

export interface LogoMeta {
  mime: string;
  version: string;
  size_bytes: number;
  updated_at: string | null;
}

export interface BrandingState {
  custom: boolean;
  logos: Record<LogoSlot, LogoMeta | null>;
  effective: Record<LogoSlot, string | null>;
}

export const BRANDING_QUERY_KEY = ["branding"] as const;

/** Same rules as the avatar upload, plus SVG. */
export const LOGO_ACCEPT = "image/png,image/jpeg,image/webp,image/svg+xml";
export const LOGO_MAX_BYTES = 5 * 1024 * 1024;

export function useBranding() {
  return useQuery({
    queryKey: BRANDING_QUERY_KEY,
    queryFn: () => api.get<BrandingState>("/api/branding"),
    staleTime: 5 * 60 * 1000,
  });
}

/**
 * Effective custom logo URL for ``slot``.
 *
 * ``ready`` stays false until ``/api/branding`` settles so callers can
 * hold the logo slot empty instead of flashing the fast2.dev default
 * before swapping in the company logo. A failed request resolves to the
 * default (``url: null``).
 */
export function useBrandLogo(slot: LogoSlot): {
  url: string | null;
  ready: boolean;
} {
  const q = useBranding();
  return {
    url: q.data?.effective[slot] ?? null,
    ready: !q.isPending,
  };
}

export function validateLogoFile(f: File): string | null {
  if (!/^image\/(png|jpeg|jpg|webp|svg\+xml)$/i.test(f.type)) {
    return "Please pick a PNG, JPEG, WebP, or SVG image.";
  }
  if (f.size > LOGO_MAX_BYTES) return "Image must be 5 MB or smaller.";
  return null;
}

/** Multipart upload — ``api.post`` JSON-serialises, so use raw fetch. */
export async function uploadLogo(
  slot: LogoSlot,
  file: File,
): Promise<BrandingState> {
  const fd = new FormData();
  fd.append("file", file);
  const headers: Record<string, string> = { Accept: "application/json" };
  if (tokens.access) headers["Authorization"] = `Bearer ${tokens.access}`;
  const res = await fetch(`/api/branding/logo/${slot}`, {
    method: "POST",
    body: fd,
    headers,
    credentials: "include",
  });
  const text = await res.text();
  let parsed: unknown = undefined;
  try {
    parsed = text ? JSON.parse(text) : undefined;
  } catch {
    parsed = text;
  }
  if (!res.ok) {
    const detail =
      parsed && typeof parsed === "object" && "detail" in parsed
        ? String((parsed as { detail: unknown }).detail)
        : res.statusText;
    throw new ApiError(res.status, parsed, detail);
  }
  return parsed as BrandingState;
}

export function deleteLogo(slot: LogoSlot): Promise<BrandingState> {
  return api.del<BrandingState>(`/api/branding/logo/${slot}`);
}

export function resetBranding(): Promise<BrandingState> {
  return api.del<BrandingState>("/api/branding");
}
