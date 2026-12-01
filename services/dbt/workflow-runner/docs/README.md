# Fast2.Dev DBT Runner Documentation

This directory contains comprehensive documentation for the Fast2.Dev DBT Runner package.

## 📚 Documentation Structure

- **README.md** - Main package documentation (in root directory)
- **CHANGELOG.md** - Version history and changes
- **CONTRIBUTING.md** - Contribution guidelines
- **LICENSE** - Apache License 2.0
- **publishing.md** - how a release is built and published to PyPI

## 🏗️ Architecture Documentation

### Operator Types

The Fast2.Dev DBT Runner provides four distinct execution operators, each optimized for specific use cases:

#### 1. K8S (Kubernetes) Operator
- **Cost**: Low
- **Speed**: Slow
- **Use Case**: Daily/nightly jobs, cost optimization
- **Characteristics**: Creates dedicated Kubernetes pods per task

#### 2. Bash Operator
- **Cost**: Medium
- **Speed**: Medium
- **Use Case**: Balanced cost-speed ratio
- **Characteristics**: Runs within Airflow worker resources

#### 3. API Operator
- **Cost**: High
- **Speed**: Fast
- **Use Case**: High performance, time-sensitive workflows
- **Characteristics**: Dedicated machine per project

#### 4. GKE Operator
- **Cost**: High
- **Speed**: Slow
- **Use Case**: Complete isolation, external workloads
- **Characteristics**: Creates dedicated GKE clusters

## 🔗 External Documentation

For platform documentation, visit:
- [Fast2.Dev](https://fast2.dev)
- [Operator documentation](operators.md)
- [Publishing to PyPI](publishing.md)

## 📖 Quick Reference

### Installation
```bash
pip install fast2dev-dbt-runner
```

### Basic Usage
```python
from fast2dev_dbt_runner import DbtManifestParserK8sOperator

operator = DbtManifestParserK8sOperator(
    task_id='run_dbt_models',
    project_id='my-gcp-project',
    dbt_project_name='my_analytics'
)
```

### Configuration Example
```python
config = {
    'PLATFORM': 'Airflow',
    'OPERATOR': 'k8s',
    'PROJECT_ID': 'my-gcp-project',
    'DBT_PROJECT_NAME': 'my_analytics',
    'DAG_SCHEDULE_INTERVAL': '@daily',
    'DATA_QUALITY': 'True'
}
```

## 🆘 Support

- **Email**: support@fast2.dev
- **Homepage**: [fast2.dev](https://fast2.dev)
- **Source / issues**: [fast2dev on GitHub](https://github.com/m7xlab/fast2.dev-platform/tree/main/services/dbt/workflow-runner)
