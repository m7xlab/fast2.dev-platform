# fast2dev-console-idp

Keycloak-based identity provider image for Fast2.Dev. Provides SSO, user management, and branding via custom themes.

## Overview

This image packages Fast2.Dev Keycloak themes and configuration on top of the official Keycloak image. It is used as the platform-wide Identity Provider (IdP) for single sign-on, user management, and federation.

## Docker Image

### Base Image
- **Base**: keycloak/keycloak:26.8.2

### Build

```bash
# Build the image
./build.sh

# Or manually
docker build -t fast2dev-console-idp .
```

## Themes

The image includes Fast2.Dev themes placed under `/opt/keycloak/themes/fast2dev` for:
- `login`
- `account`
- `admin`

To select the theme, set the following Keycloak realm settings:
- Login Theme: `fast2dev`
- Account Theme: `fast2dev`
- Admin Console Theme: `fast2dev`

## Configuration (env examples)

- `KEYCLOAK_ADMIN` / `KEYCLOAK_ADMIN_PASSWORD` – bootstrap admin user
- `KC_PROXY` – proxy mode (e.g., `edge`)
- `KC_HOSTNAME` – external hostname
- `KC_DB` / `KC_DB_URL` / `KC_DB_USERNAME` / `KC_DB_PASSWORD` – database settings
- `JAVA_OPTS_APPEND` – JVM tuning if needed

See the Keycloak server configuration guide (https://www.keycloak.org/server/all-config) for every option.

## Usage

- Deploy as a StatefulSet/Deployment and expose via Ingress
- Configure realms, identity providers, and clients per Fast2.Dev environments
- Apply the `fast2dev` themes in realm settings

## Getting Help

- **Documentation**: https://fast2.dev/docs/
- **Issues**: https://github.com/m7xlab/fast2dev-console-idp/issues
- **Email**: support@fast2.dev

## License

This project is licensed under the Apache License 2.0 - see the LICENSE file for details.
