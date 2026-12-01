# Use the official Keycloak image as the base
FROM keycloak/keycloak:26.8.2
LABEL maintainer=support@fast2.dev

# Switch to root user to have permission to copy files
USER root

# Copy your local theme files to the Keycloak themes directory
COPY themes /opt/keycloak/themes/

# Set the correct permissions for the new theme files
RUN chown -R 1000:root /opt/keycloak/themes && \
    chmod -R g+rwX /opt/keycloak/themes

# Switch back to the non-root user
USER 1000