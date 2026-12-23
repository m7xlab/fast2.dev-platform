import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";

export type VersionLevel = "current" | "update" | "outdated" | "security" | "unknown";

export interface PlatformVersion {
  check_enabled: boolean;
  installed: string | null;
  latest: string | null;
  latest_url: string | null;
  latest_published_at: string | null;
  releases_url: string;
  behind: number;
  security: boolean;
  level: VersionLevel;
  checked_at: string | null;
  error: string | null;
}

export function usePlatformVersion(enabled: boolean) {
  return useQuery({
    queryKey: ["admin", "platform-version"],
    queryFn: () => api.get<PlatformVersion>("/api/admin/platform-version"),
    enabled,
    staleTime: 30 * 60 * 1000,
    refetchInterval: 60 * 60 * 1000,
    retry: false,
  });
}

export const NEEDS_UPGRADE: VersionLevel[] = ["update", "outdated", "security"];
