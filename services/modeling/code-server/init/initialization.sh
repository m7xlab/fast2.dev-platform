#!/bin/sh

# Set local app path
export PATH="$HOME/.local/bin:$PATH"

# Function to create directory
create_directory() {
    local dir=$1
    [ -d "$dir" ] || mkdir -p "$dir"
}

create_directory "/home/coder/.ssh"
chmod 700 /home/coder/.ssh
find /home/coder/.ssh -maxdepth 1 -type f ! -name '*.pub' ! -name known_hosts -exec chmod 600 {} +
create_directory "/home/coder/.local/share/code-server/extensions"
create_directory "/home/coder/.local/share/code-server/User"

for src in /opt/duckdb/extensions/*/; do
    [ -d "$src" ] || continue
    dest="/home/coder/.duckdb/extensions/$(basename "$src")"
    [ -d "$dest" ] || { create_directory "/home/coder/.duckdb/extensions" && cp -r "$src" "$dest"; }
done

SETUP_FLAG_FILE="/home/coder/.local/share/code-server/.initial_setup_complete_v1.1.1"
EXTENSIONS_DIR="/home/coder/.local/share/code-server/extensions"
BAKED_EXTENSIONS_DIR="/opt/code-server/extensions"

list_extensions() {
    code-server --list-extensions 2>/dev/null | grep -E '^[A-Za-z0-9][A-Za-z0-9-]*\.[A-Za-z0-9][A-Za-z0-9.-]*$'
}

if [ ! -f "$SETUP_FLAG_FILE" ]; then
    echo "Performing initial setup..."
    installed=$(list_extensions)
    if [ -z "$installed" ] && [ -f "$BAKED_EXTENSIONS_DIR/extensions.json" ]; then
        echo "Copying VS Code extensions from the image..."
        cp -a "$BAKED_EXTENSIONS_DIR/." "$EXTENSIONS_DIR/"
        sed -i "s#$BAKED_EXTENSIONS_DIR#$EXTENSIONS_DIR#g" "$EXTENSIONS_DIR/extensions.json"
        installed=$(list_extensions)
    fi
    for extension in ms-python.python redhat.vscode-yaml ms-toolsai.jupyter ms-toolsai.jupyter-renderers oderwat.indent-rainbow innoverio.vscode-dbt-power-user; do
        if printf '%s\n' "$installed" | grep -qix "$extension"; then
            echo "Extension $extension is already installed"
        else
            echo "Installing extension $extension..."
            code-server --install-extension "$extension" >/dev/null 2>&1 || echo "Warning: Failed to install extension $extension"
        fi
    done
    touch "$SETUP_FLAG_FILE"
    echo "Initial setup completed successfully"
else
    echo "Initial setup already completed, skipping extension installation"
fi

installed=$(list_extensions)
for extension in sqlfluff.vscode-sqlfluff anthropic.claude-code openai.chatgpt google.antigravity Google.google-antigravity; do
    if printf '%s\n' "$installed" | grep -qix "$extension"; then
        code-server --uninstall-extension "$extension" >/dev/null 2>&1 || true
    fi
done

/usr/init/ai_tools_setup.sh || echo "Warning: AI tools setup failed"

. /usr/init/git_cli_env.sh
if [ -n "${GITEA_HOST:-}" ]; then
    tea login delete workspace >/dev/null 2>&1 || true
    tea login add --name workspace --url "$GITEA_HOST" --token "$GITEA_ACCESS_TOKEN" >/dev/null 2>&1 \
        || echo "Warning: tea login failed"
fi

# Install vscode Settings
echo 'Installing vscode Settings...'
VSCODE_USER_DIR=/home/coder/.local/share/code-server/User
for f in /usr/settings/required_settings.json /usr/settings/default_settings.json /usr/settings/tasks.json; do
    if [ ! -e "$f" ]; then
        echo "Error: $f does not exist. Aborting."
        exit 1
    fi
done
if python3 /usr/init/merge_vscode_settings.py settings \
    "$VSCODE_USER_DIR/settings.json" \
    /usr/settings/required_settings.json \
    /usr/settings/default_settings.json \
    /home/coder/.local/share/code-server/.f2d_default_settings.json; then
    echo "VSCode settings have been configured."
else
    echo "Warning: VS Code settings were not updated"
fi
if python3 /usr/init/merge_vscode_settings.py tasks "$VSCODE_USER_DIR/tasks.json" /usr/settings/tasks.json \
    /home/coder/.local/share/code-server/.f2d_tasks.json; then
    echo "VSCode tasks have been configured."
else
    echo "Warning: VS Code tasks were not updated"
fi

# Function to setup SSH keys from environment variables
setup_ssh_keys() {
    if [ -n "$SSH_PRIVATE_KEY" ]; then
        echo "Setting up SSH keys from environment variables..."
        mkdir -p /home/coder/.ssh
        chmod 700 /home/coder/.ssh
        (umask 077; echo "$SSH_PRIVATE_KEY" > /home/coder/.ssh/id_ed25519)
        chmod 600 /home/coder/.ssh/id_ed25519
        if [ -n "$SSH_PUBLIC_KEY" ]; then
            echo "$SSH_PUBLIC_KEY" > /home/coder/.ssh/id_ed25519.pub
        fi
        touch /home/coder/.ssh/known_hosts
        return 0
    fi
    return 1
}

# Function to extract hostname from URL
extract_hostname() {
    url=$1
    hostname=$(echo "$url" | sed -e 's|^https\?://||' -e 's|^git@||' -e 's|:|/|' -e 's|/.*$||')
    echo "$hostname"
}

# Function to setup git provider specific configurations
setup_git_provider() {
    local provider=$1
    local host=$2
    
    echo "Setting up Git provider: $provider"
    
    # Add SSH host key with retry
    local retry_count=0
    local max_retries=3
    
    while [ $retry_count -lt $max_retries ]; do
        if ssh-keyscan -H "$host" >> /home/coder/.ssh/known_hosts 2>/dev/null; then
            echo "Successfully added SSH host key for $host"
            return 0
        fi
        retry_count=$((retry_count + 1))
        echo "Retry $retry_count/$max_retries: Failed to fetch SSH host key for $host"
        sleep 2
    done
    
    echo "Warning: Failed to fetch SSH host key for $host after $max_retries attempts"
    return 1
}

REPO_DIR="/home/coder/fast2dev_notebook/dbt-data-model"

# Check if the repository directory exists
if [ ! -d "$REPO_DIR" ]; then
    echo "Cloning Data Model repository..."
    
    # Validate required environment variables
    if [ -z "$GIT_REPO_URL" ]; then
        echo "Error: GIT_REPO_URL environment variable is not set"
        exit 1
    fi

    if [ -z "$GIT_PROVIDER" ]; then
        echo "Error: GIT_PROVIDER environment variable is not set"
        exit 1
    fi

    # Determine authentication method
    if [ -n "$SSH_PRIVATE_KEY" ]; then
        GIT_PROVIDER_AUTHENTICATION="DEPLOY_KEYS"
    elif [ -n "$GROUP_ACCESS_TOKEN" ] && [ -n "$GROUP_ACCESS_TOKEN_NAME" ]; then
        GIT_PROVIDER_AUTHENTICATION="ACCESS_TOKEN"
    else
        echo "Error: Neither SSH keys nor access token credentials provided"
        exit 1
    fi

    # Extract hostname and setup git provider
    GIT_SSH_HOST=$(extract_hostname "$GIT_REPO_URL")
    setup_git_provider "$GIT_PROVIDER" "$GIT_SSH_HOST"

    case "$GIT_PROVIDER_AUTHENTICATION" in
        "ACCESS_TOKEN")
            echo "Using access token authentication..."
            protocol="https://"
            git_repo_no_protocol=$(echo "$GIT_REPO_URL" | sed "s@$protocol@@g")
            if ! git clone "${protocol}${GROUP_ACCESS_TOKEN_NAME}:${GROUP_ACCESS_TOKEN}@${git_repo_no_protocol}" "$REPO_DIR"; then
                echo "Error: Failed to clone repository using access token"
                exit 1
            fi
            ;;
            
        "DEPLOY_KEYS")
            echo "Using SSH key authentication..."
            if ! setup_ssh_keys; then
                echo "Error: Failed to setup SSH keys"
                exit 1
            fi
            
            # Convert HTTPS URL to SSH URL if needed
            if echo "$GIT_REPO_URL" | grep -q "^https://"; then
                git_repo_ssh=$(echo "$GIT_REPO_URL" | sed -e 's|^https://||')
                repo_path=$(echo "$git_repo_ssh" | sed -e 's|^[^/]*/||')
                ssh_url="git@${GIT_SSH_HOST}:${repo_path}"
            else
                ssh_url="$GIT_REPO_URL"
            fi
            
            echo "Attempting to clone using SSH URL: $ssh_url"
            if ! git clone "$ssh_url" "$REPO_DIR"; then
                echo "Error: Failed to clone repository using SSH"
                exit 1
            fi
            ;;
    esac

    # Change directory to repository
    cd "$REPO_DIR" || exit 1

    # Configure git user if provided
    if [ -n "$GIT_USER_NAME" ] && [ -n "$GIT_USER_EMAIL" ]; then
        git config user.name "$GIT_USER_NAME"
        git config user.email "$GIT_USER_EMAIL"
    fi

    echo "Repository successfully cloned and configured."

    # Cleanup SSH keys but preserve known_hosts
    if [ "$GIT_PROVIDER_AUTHENTICATION" = "DEPLOY_KEYS" ]; then
        echo "Cleaning up SSH keys..."
        rm -f /home/coder/.ssh/id_ed25519
        rm -f /home/coder/.ssh/id_ed25519.pub
    fi
else
    echo "Directory $REPO_DIR already exists. Skipping clone."
fi