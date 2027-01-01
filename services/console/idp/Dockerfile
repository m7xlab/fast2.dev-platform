# Use the official Keycloak image as the base
FROM keycloak/keycloak:26.8.4
LABEL maintainer=support@fast2.dev

# Switch to root user to have permission to copy files
USER root

# Copy your local theme files to the Keycloak themes directory
COPY themes /opt/keycloak/themes/

# Set the correct permissions for the new theme files
RUN v=$(sha256sum /opt/keycloak/themes/fast2dev/login/resources/css/fast2dev.css | cut -c1-12) && \
    sed -i "s|css/fast2dev.css\$|css/fast2dev.css?v=${v}|" /opt/keycloak/themes/fast2dev/login/theme.properties && \
    grep -q "fast2dev.css?v=${v}" /opt/keycloak/themes/fast2dev/login/theme.properties && \
    chown -R 1000:root /opt/keycloak/themes && \
    chmod -R g+rwX /opt/keycloak/themes

# Switch back to the non-root user
USER 1000