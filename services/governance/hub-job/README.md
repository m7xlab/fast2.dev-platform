# Data Governance Hub Dependencies Job

A main platform deployment image for initial data platform deployment and DataHub project configuration with metadata scraping integrations between sources and destinations.

## Overview

This Docker image provides automated post-deployment configuration for DataHub data governance platforms. It's designed to be used during main platform deployment to automatically configure DataHub services, set up user roles and permissions, establish metadata scraping integrations, and manage vault-based secret storage for the Fast2.Dev data governance ecosystem.

## Architecture

### Core Components

**Vault Integration Manager**: Handles authentication and secret management with the platform's HashiCorp Vault, supporting secure credential storage and retrieval.

**DataHub Configuration Manager**: Manages DataHub project setup including user authentication, role assignments, and group management through GraphQL API interactions.

**Token Management System**: Creates and manages personal access tokens for DataHub API access, storing them securely in vault systems for CI/CD workflows.

**Ingestion Setup Manager**: Configures metadata ingestion pipelines for various data sources and destinations, establishing the foundation for automated metadata collection.

## Docker Image

### Base Image
- **Base**: Python 3.11.11-slim-bullseye

### Build

```bash
# Build the image
./run.sh

# Or manually
docker build -t data-governance-hub-job .
```

### Build Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `build_for` | Target platform for the build | `linux/amd64` |

### Environment Variables

The container expects the following environment variables:

- `DATAHUB_URL` - DataHub frontend URL (defaults to in-cluster service)
- `DATAHUB_GSM_URL` - DataHub GMS URL (defaults to in-cluster service)
- `BI_SYSTEM` - Target BI system identifier (required)
- `DATA_REPLICATION_API_URL` - Airbyte server URL; the Airbyte source is created only when it answers (optional)
- `DATA_REPLICATION_DEFAULT_DESTINATION_TYPE` - Default destination type for data replication (required)
- `SECRET_FILE` - Path to local vault secret file (default: `/tmp/vault.json`)

### Configuration Files

The image supports configuration through the following files:

- `data-governance-post-deploy-job.yaml`: Kubernetes Job template for post-deployment execution
- `customer_data_governance_hub_operator.py`: Main Python application for DataHub configuration

## Main Functionality

### Automated DataHub Setup

The image orchestrates a complete DataHub configuration workflow:

1. **Service Availability Check**: Waits for DataHub frontend and GMS services to become available
2. **User Authentication**: Authenticates with DataHub using credentials from Kubernetes secrets
3. **User Management**: Activates default users and assigns appropriate roles (Admin, Reader, Editor)
4. **Group Configuration**: Creates and manages user groups with proper role assignments
5. **Token Generation**: Creates personal access tokens for API access
6. **Ingestion Setup**: Configures metadata ingestion pipelines for data sources and destinations

### Vault Integration

- **Local Vault**: Direct integration with HashiCorp Vault using hvac client
- **Secret Management**: Secure storage and retrieval of access tokens and credentials

### Error Handling

- Comprehensive service availability checking with configurable timeouts
- Graceful handling of vault authentication failures
- Detailed logging for troubleshooting configuration issues
- Proper cleanup of temporary resources and connections

### Maintenance Tasks

- **Health Monitoring**: Checks DataHub service availability and vault connectivity
- **Credential Management**: Manages user credentials and access tokens securely
- **Role Synchronization**: Ensures proper user roles and permissions are maintained

## Testing

### Health Checks

The image includes built-in health checks:

```bash
# Check container health
docker inspect --format='{{.State.Health.Status}}' data-governance-hub-job

# View health check logs
docker inspect --format='{{range .State.Health.Log}}{{.Output}}{{end}}' data-governance-hub-job
```

## Troubleshooting

### Common Issues

#### Issue: DataHub Service Unavailable
**Problem**: Timeout waiting for DataHub services to become available

**Solution**: Verify DataHub deployment is complete and services are running in the target namespace

#### Issue: Vault Authentication Failure
**Problem**: Failed to authenticate with vault system

**Solution**: Check vault credentials and ensure proper access permissions are configured

#### Issue: User Role Assignment Failure
**Problem**: GraphQL mutations fail when assigning user roles

**Solution**: Verify DataHub user credentials and ensure proper GraphQL API access

#### Issue: Secret Storage Failure
**Problem**: Unable to store access tokens in vault

**Solution**: Check vault permissions and ensure proper secret paths are configured

### Getting Help

- **Documentation**: [Fast2.Dev Documentation](https://fast2.dev/docs/)
- **Issues**: [GitHub Issues](https://github.com/m7xlab/fast2dev-platform-images/issues)
- **Email**: support@fast2.dev

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Add tests if applicable
5. Submit a pull request

## License

Licensed under the [Apache License 2.0](https://github.com/m7xlab/fast2.dev-platform/blob/main/LICENSE). Copyright 2026 M7XLab.

## Support and Maintain by M7XLab

For support and questions, contact: support@fast2.dev
