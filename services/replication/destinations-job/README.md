# Data Replication Destinations Job

A main platform deployment image for configuring data warehouse destinations during initial data platform deployment, supporting multiple data warehouse types including BigQuery, Snowflake, and Redshift.

## Overview

This Docker image provides automated data warehouse destination configuration for the Fast2.Dev data replication platform. It's designed to be used during main platform deployment to automatically configure customer-chosen data warehouse destinations, set up necessary infrastructure components, and establish data replication endpoints. The image supports multiple data warehouse platforms and handles the complete setup process including bucket creation, authentication, and destination registration.

## Architecture

### Core Components

**Data Warehouse Configuration Manager**: Handles the setup and configuration of different data warehouse destinations based on customer preferences and platform requirements.

**Google Cloud Storage Manager**: Manages GCS bucket creation, HMAC key generation, and storage configuration for BigQuery destinations.

**Data Replication API Integration**: Interfaces with the data replication service to create and configure destination definitions and endpoints.

**Workspace Management**: Handles workspace identification and destination registration within the data replication platform.

**Authentication Manager**: Manages service account authentication and credential generation for secure data warehouse access.

## Docker Image

### Base Image
- **Base**: Python 3.11.11-slim-bullseye

### Build

```bash
# Build the image
docker build -t data-replication-destinations .

# Or manually
docker build -t data-replication-destinations .
```

### Build Arguments

| Argument | Description | Default |
|----------|-------------|---------|
| `build_for` | Target platform for the build | `linux/amd64` |

### Environment Variables

The container expects the following environment variables:

- `DATA_SYNC_BASE_API_URL` - Base URL for data replication API (defaults to in-cluster service)
- `DATA_SYNC_V1_BASE_API_URL` - V1 API URL for data replication webserver (defaults to in-cluster service)
- `CUSTOMER` - Customer identifier for resource naming
- `DESTINATION_TYPE` - Type of data warehouse (bigquery, snowflake, redshift)

**BigQuery-specific variables:**
- `GCP_PROJECT_REGION` - Google Cloud project region
- `GCP_PROJECT_ID` - Google Cloud project ID
- `GCP_DATA_REPLICATION_SA_NAME` - GCP service account name for data replication

### Configuration Files

The image supports configuration through the following files:

- `data_replication_destination.py`: Main Python application for destination configuration
- `requirements.txt`: Python dependencies for the application

## Main Functionality

### Automated Destination Setup

The image orchestrates a complete data warehouse destination configuration workflow:

1. **Environment Validation**: Validates all required environment variables are present
2. **Workspace Identification**: Retrieves the data replication workspace ID
3. **Destination Type Processing**: Handles configuration based on selected data warehouse type
4. **Infrastructure Setup**: Creates necessary cloud resources (buckets, datasets, etc.)
5. **Authentication Configuration**: Sets up service accounts and credentials
6. **Destination Registration**: Registers the destination with the data replication platform

### Supported Data Warehouse Types

**BigQuery (Fully Implemented)**:
- GCS bucket creation with proper naming conventions
- HMAC key generation for secure authentication
- Dataset creation with customer-specific naming
- Both standard and legacy destination definitions
- Automatic duplicate detection and prevention

**Snowflake (Coming Soon)**:
- Planned support for Snowflake destination configuration
- Will include user authentication and warehouse setup

**Redshift (Coming Soon)**:
- Planned support for Amazon Redshift destination configuration
- Will include cluster configuration and database setup

### Error Handling

- Comprehensive validation of environment variables before processing
- Graceful handling of existing destinations (skips if already configured)
- Detailed logging for troubleshooting configuration issues
- Proper error reporting for unsupported destination types

### Maintenance Tasks

- **Destination Health Monitoring**: Checks destination availability and configuration
- **Resource Management**: Manages cloud resources with proper naming and organization
- **Credential Management**: Handles secure storage and rotation of authentication credentials
- **Configuration Validation**: Ensures proper setup of all destination components

## Testing

### Health Checks

The image includes built-in health checks:

```bash
# Check container health
docker inspect --format='{{.State.Health.Status}}' data-replication-destinations

# View health check logs
docker inspect --format='{{range .State.Health.Log}}{{.Output}}{{end}}' data-replication-destinations
```

## Troubleshooting

### Common Issues

#### Issue: Missing Environment Variables
**Problem**: Configuration fails due to missing required environment variables

**Solution**: Ensure all required environment variables are set for the selected destination type

#### Issue: BigQuery Destination Already Exists
**Problem**: Attempting to create a BigQuery destination that already exists

**Solution**: The system automatically detects existing destinations and skips creation

#### Issue: GCS Bucket Creation Failure
**Problem**: Failed to create Google Cloud Storage bucket

**Solution**: Verify GCP service account permissions and project configuration

#### Issue: Data Replication API Unavailable
**Problem**: Cannot connect to data replication service APIs

**Solution**: Verify data replication services are running and accessible

#### Issue: Unsupported Destination Type
**Problem**: Attempting to configure an unsupported data warehouse type

**Solution**: Currently only BigQuery is fully supported; Snowflake and Redshift are coming soon

### Getting Help

- **Documentation**: [Fast2.Dev Documentation](https://fast2.dev/docs/)
- **Issues**: [GitHub Issues](https://github.com/m7xlab/data-replication-destinations/issues)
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
