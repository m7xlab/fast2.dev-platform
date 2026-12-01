# Keycloak OIDC setup for Airflow

## Why this doc exists

Airflow's FAB `get_oauth_user_info` reads `/userinfo` and (for the "other providers" branch, which matches `Fast2.Dev-SSO`) hardcodes `role_keys` to `data.get("groups", [])`. For this to map to FAB roles via `AUTH_ROLES_MAPPING = {"Admin": ["Admin"], ...}`, `Admin` must appear in `/userinfo` somewhere reachable. Keycloak does **not** put realm roles in the `groups` claim by default — that array only contains Keycloak group memberships. Realm roles have to be exposed via a protocol mapper.

## Required Keycloak client mapper

On the `airflow-fast2dev-data-platform` client (or whatever the airflow OIDC client is called) → **Client scopes** → click the assigned scope (e.g. `airflow-fast2dev-data-platform-dedicated`) → **Mappers** tab → **Add mapper** → **By configuration** → **Realm Role**:

| field | value |
|---|---|
| Name | `realm roles to userinfo` |
| Token claim name | **`roles`** (top-level; matches what the helm `oauth_user_info` reads) |
| **Add to userinfo** | **ON** ← critical |
| Multivalued | ON |
| JSON type | (n/a for multivalued) |
| Include in ID token | (off is fine; helm reads userinfo) |
| Include in access token | (already on by default) |

If the realm role mapper already exists (Keycloak ships one on most clients), the only required change is toggling **Add to userinfo: ON** and confirming the claim name is `roles` (not `realm_access.roles`).

## Resulting `/userinfo` payload

```json
{
  "sub": "05965303-435f-4187-93e7-06d49c00b637",
  "email_verified": true,
  "name": "Administrator Fast2.Dev Data Platform",
  "groups": [
    "/Access Management/Administrators",
    "/Data Platform Services/Data_Orchestration",
    "..."
  ],
  "roles": [
    "consoleAdmin",
    "default-roles-fast2.dev-platform",
    "offline_access",
    "uma_authorization",
    "Admin"
  ],
  "preferred_username": "administrator",
  "given_name": "Administrator",
  "family_name": "Fast2.Dev Data Platform",
  "email": "administrator@data.fast2.dev"
}
```

The helm `CustomSecurityManager.oauth_user_info` reads `me.get("roles", [])` and returns it as `role_keys`. `AUTH_ROLES_MAPPING` then maps `"Admin"` → FAB `Admin`. Done.

## Why not `realm_access.roles`?

That's the JWT-canonical path and would also work, but the airflow helm config reads `roles` (top-level). Changing the Keycloak claim name later requires a helm-side change too. Pick one and keep them aligned.

## How to verify

From any pod with network access to Keycloak:

```bash
# Get a token via password grant or client_credentials, then:
TOKEN="<paste>"
REALM="data"
curl -s -H "Authorization: Bearer $TOKEN" \
  "https://login.data.fast2.dev/realms/$REALM/protocol/openid-connect/userinfo" | jq .
```

Expected: the JSON contains a top-level `"roles": [...]` array with `"Admin"` for admin users. If the array is missing, the FAB role mapping falls through to `AUTH_USER_REGISTRATION_ROLE = "Viewer"` and admin-only endpoints (`/api/v2/plugins`, etc.) return 403.

## Airflow side (helm values)

`template_values.yaml` references the ConfigMap via:

```yaml
apiServer:
  apiServerConfig: ~
  apiServerConfigConfigMapName: airflow-oidc-webserver-config
```

The ConfigMap YAML lives at `webserver-config/configmap.yaml` in the chart directory. Apply once per cluster:

```bash
kubectl apply -f webserver-config/configmap.yaml
```

The Python file in `webserver-config/webserver_config.py` defines a small `CustomSecurityManager(FabAirflowSecurityManagerOverride)` subclass with `oauth_user_info` reading `me.get("roles", [])`, plus `SECURITY_MANAGER_CLASS = CustomSecurityManager` to register it with FAB. Without the `SECURITY_MANAGER_CLASS` line FAB silently uses the base class and the subclass is never instantiated.

### Runtime config via env vars

The Python reads runtime config from env vars instead of values templated into the file:

| env var | source | purpose |
|---|---|---|
| `OIDC_ISSUER_URL` | `apiServer.env` (templated from `oauth_realm_url`) | Keycloak realm issuer URL |
| `CLIENT_ID` | `extraEnvFrom` → `airflow-sso-clients-secrets` | OIDC client ID |
| `CLIENT_SECRET` | `extraEnvFrom` → `airflow-sso-clients-secrets` | OIDC client secret |
| `OIDC_PROVIDER_NAME` | default `Fast2.Dev-SSO` | Provider name shown on login button |

This keeps the Python file static and reusable across environments — only the env-var values change per cluster.

## Troubleshooting

- **User logs in but gets Viewer**: `/userinfo` is missing the `roles` array. Check the protocol mapper above and confirm **Add to userinfo: ON**.
- **User gets `Updated user …` log but role doesn't change**: `AUTH_ROLES_SYNC_AT_LOGIN` isn't doing the upgrade — confirm it's `True` and the user re-logs in.
- **403 on `/api/v2/plugins`** (and other admin-only endpoints): Viewer role confirmed; either the userinfo mapper is off or `CustomSecurityManager` isn't being registered (`SECURITY_MANAGER_CLASS` missing).
- **Login redirects back to Keycloak with no error**: client secret mismatch or `audience`/`issuer` mismatch. Check `CLIENT_ID` / `CLIENT_SECRET` env vars in `airflow-sso-clients-secrets`.
- **`SECURITY_MANAGER_CLASS must extend FabAirflowSecurityManagerOverride`**: subclass import path is wrong or the class doesn't actually extend the override class.