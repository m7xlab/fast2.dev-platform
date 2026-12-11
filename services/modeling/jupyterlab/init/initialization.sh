#!/bin/sh
# JupyterLab flavour bootstrap — mirrors services/modeling/code-server/init/initialization.sh
# so both flavours respond identically to the same k8s env vars (GIT_REPO_URL, GIT_PROVIDER,
# SSH_*, GROUP_ACCESS_TOKEN_*). Differences vs code-server flavour:
#   - HOME=/home/jovyan (vs /home/coder)
#   - skip the VS Code extensions / settings.json blocks (those are a code-server concern)
#   - run the jupyter-friendly dbt profile split at the end via python rather than yqs jq

set -e

export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"

/usr/init/ai_tools_setup.sh || echo "[init] AI tools setup failed" 1>&2

for src in /opt/duckdb/extensions/*/; do
    [ -d "$src" ] || continue
    dest="$HOME/.duckdb/extensions/$(basename "$src")"
    [ -d "$dest" ] || { mkdir -p "$HOME/.duckdb/extensions" && cp -r "$src" "$dest"; }
done

# If neither SSH keys nor access token credentials are present, skip the git
# clone (env vars are only set on the customization initContainer, not the
# main container). Hardcode the jupyterhub-singleuser command rather than
# relying on $@, which is empty in the main container's pod spec.
if [ -z "$SSH_PRIVATE_KEY" ] && [ -z "$GROUP_ACCESS_TOKEN" ]; then
    echo "[init] no git credentials in this container - skipping clone" 1>&2
    exec jupyterhub-singleuser --ip=0.0.0.0 --port=8888 --no-browser
fi

create_directory() {
    dir=$1
    [ -d "$dir" ] || mkdir -p "$dir"
}

create_directory "$HOME/.ssh"
create_directory "$HOME/.local/share/jupyter"
create_directory "$HOME/work"

chmod 700 "$HOME/.ssh"
find "$HOME/.ssh" -maxdepth 1 -type f ! -name '*.pub' ! -name known_hosts -exec chmod 600 {} +

setup_ssh_keys() {
    [ -n "$SSH_PRIVATE_KEY" ] || return 1
    mkdir -p "$HOME/.ssh"
    chmod 700 "$HOME/.ssh"
    (umask 077; echo "$SSH_PRIVATE_KEY" > "$HOME/.ssh/id_ed25519")
    chmod 600 "$HOME/.ssh/id_ed25519"
    if [ -n "$SSH_PUBLIC_KEY" ]; then
        echo "$SSH_PUBLIC_KEY" > "$HOME/.ssh/id_ed25519.pub"
    fi
    touch "$HOME/.ssh/known_hosts"
}

extract_hostname() {
    echo "$1" | sed -e 's|^https\?://||' -e 's|^git@||' -e 's|:|/|' -e 's|/.*$||'
}

setup_git_provider() {
    provider=$1; host=$2
    retry=0
    while [ $retry -lt 3 ]; do
        if ssh-keyscan -H "$host" >> "$HOME/.ssh/known_hosts" 2>/dev/null; then
            return 0
        fi
        retry=$((retry + 1))
        sleep 2
    done
    return 1
}

REPO_DIR="$HOME/fast2dev_notebook/dbt-data-model"

if [ ! -d "$REPO_DIR" ]; then
    : "${GIT_REPO_URL:?GIT_REPO_URL environment variable is not set}"
    : "${GIT_PROVIDER:?GIT_PROVIDER environment variable is not set}"

    if [ -n "$SSH_PRIVATE_KEY" ]; then
        AUTH="DEPLOY_KEYS"
    elif [ -n "$GROUP_ACCESS_TOKEN" ] && [ -n "$GROUP_ACCESS_TOKEN_NAME" ]; then
        AUTH="ACCESS_TOKEN"
    else
        echo "Error: Neither SSH keys nor access token credentials provided" >&2
        exit 1
    fi

    GIT_SSH_HOST=$(extract_hostname "$GIT_REPO_URL")
    setup_git_provider "$GIT_PROVIDER" "$GIT_SSH_HOST"

    case "$AUTH" in
        ACCESS_TOKEN)
            git_repo_no_protocol=$(echo "$GIT_REPO_URL" | sed "s@https://@@g")
            git clone "https://${GROUP_ACCESS_TOKEN_NAME}:${GROUP_ACCESS_TOKEN}@${git_repo_no_protocol}" "$REPO_DIR"
            ;;
        DEPLOY_KEYS)
            setup_ssh_keys
            if echo "$GIT_REPO_URL" | grep -q "^https://"; then
                repo_path=$(echo "$GIT_REPO_URL" | sed -e 's|^https://||' -e 's|^[^/]*/||')
                ssh_url="git@${GIT_SSH_HOST}:${repo_path}"
            else
                ssh_url="$GIT_REPO_URL"
            fi
            git clone "$ssh_url" "$REPO_DIR"
            ;;
    esac

    cd "$REPO_DIR"
    if [ -n "$GIT_USER_NAME" ] && [ -n "$GIT_USER_EMAIL" ]; then
        git config user.name "$GIT_USER_NAME"
        git config user.email "$GIT_USER_EMAIL"
    fi

    if [ "$AUTH" = "DEPLOY_KEYS" ]; then
        rm -f "$HOME/.ssh/id_ed25519" "$HOME/.ssh/id_ed25519.pub"
    fi
fi

# Persist the data-modeling guide in the user's home so the README link is available in JupyterLab too.
cp /usr/init/data-modeling.md "$HOME/data-modeling.md"

# DEBUG: dump relevant env vars to stderr so we can diagnose missing-credential failures.
echo "DEBUG init env: $(env | grep -E '^(GIT_|SSH_|GROUP_|CUSTOMER|JUPYTERHUB_)' | sort)" 1>&2
echo "DEBUG REPO_DIR: $REPO_DIR" 1>&2
echo "DEBUG HOME: $HOME" 1>&2

# Hand off to whatever JupyterHub passed in CMD (jupyterhub-singleuser by default).
exec "$@"
