# Sourced by every bash shell: signs the git host CLI of the chosen provider in with the workspace token.
if [ -n "${GROUP_ACCESS_TOKEN:-}" ] && [ -n "${GIT_REPO_URL:-}" ]; then
    case "$GIT_REPO_URL" in
        http://*|https://*)
            __git_url=$(printf '%s' "$GIT_REPO_URL" | sed -E 's#^(https?)://([^@/]+@)?([^/]+).*#\1://\3#' | tr 'A-Z' 'a-z') ;;
        *)
            __git_url="https://$(printf '%s' "$GIT_REPO_URL" | sed -E 's#^([a-z+]+://)?([^@/]+@)?([^:/]+).*#\3#' | tr 'A-Z' 'a-z')" ;;
    esac
    __git_host=${__git_url#*://}
    case "$(printf '%s' "${MCP_GIT_PROVIDER:-${GIT_PROVIDER:-}}" | tr 'A-Z' 'a-z')" in
        github)
            export GH_TOKEN="$GROUP_ACCESS_TOKEN"
            if [ "$__git_host" != "github.com" ]; then export GH_HOST="$__git_host"; fi
            ;;
        gitlab|fast2dev)
            export GITLAB_TOKEN="$GROUP_ACCESS_TOKEN" GITLAB_HOST="$__git_url"
            ;;
        gitea)
            export GITEA_ACCESS_TOKEN="$GROUP_ACCESS_TOKEN" GITEA_HOST="$__git_url"
            ;;
    esac
    unset __git_host __git_url
fi
