import subprocess
import os
import shutil
import json
import sys
import argparse
from jinja2 import Environment, FileSystemLoader, select_autoescape
import logging
import time
import datetime


# Configure logging - only set up when explicitly called
def setup_logging(log_file="aws_deployment.log", debug=False):
    """Setup logging configuration to avoid duplication"""
    root_logger = logging.getLogger()
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    log_level = logging.DEBUG if debug else logging.INFO
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')

    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(formatter)
    file_handler.setLevel(log_level)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.setLevel(log_level)

    root_logger.setLevel(log_level)
    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

    return logging.getLogger('aws_deployer')


# Initialize logger as None - will be set up when needed
logger = None


class AmazonCloudManager:
    """Deploy Fast2.Dev infrastructure on AWS (EKS) with Terragrunt.

    Mirrors the structure of GoogleCloudManager so that the CLI orchestration,
    InfrastructureDeploymentOperator mapping and phase flow stay symmetric across
    clouds. The differences are AWS-native:
      * authentication is the AWS credential chain (profile / access keys / env /
        instance role) validated with ``aws sts get-caller-identity`` - there is no
        OAuth token refresh to perform;
      * remote state lives in S3 + DynamoDB instead of a GCS bucket;
      * the kubeconfig is produced by ``aws eks update-kubeconfig`` rather than a
        terraform output stack, because the eks module only exports the OIDC ARN.

    DNS follows the same model as GCP: a cloud-native hosted zone (Route53) is
    created next to the platform for the ``{customer}.{domain}`` subdomain and the
    parent zone delegates to it. Only self-managed/on-prem deployments pick their
    own DNS.
    """

    def __init__(self, deployment, customer, domain_name, admin_email, whitelisted_ips, region,
                 account_id=None, cloud_provider=None,
                 # Networking (advanced)
                 vpc_cidr=None, private_subnets=None, public_subnets=None, az_size=None,
                 # EKS (advanced)
                 cluster_name=None, cluster_version=None, eks_instance_types=None,
                 eks_capacity_type=None, eks_min_size=None, eks_max_size=None, eks_desired_size=None,
                 eks_disk_size=None, cluster_endpoint_public_access_cidrs=None,
                 # DNS delegation parent (where the NS records are created)
                 parent_dns_provider=None, parent_dns_zone_name=None, parent_dns_project_id=None,
                 # State management
                 terraform_state=None, state_bucket=None, state_region=None, state_dynamodb_table=None,
                 # Authentication
                 aws_profile=None, aws_access_key_id=None, aws_secret_access_key=None,
                 aws_session_token=None, assume_role_arn=None,
                 metadata_collector=None, logger=None, dry_run=False):
        self.metadata_collector = metadata_collector
        self.logger = logger or logging.getLogger(__name__)
        self.dry_run = dry_run

        # Core - Basic
        self.cloud_provider = cloud_provider if cloud_provider else "aws"
        self.deployment_environemnt = deployment
        self.customer = customer
        self.domain_name = domain_name
        self.region = region
        self.account_id = account_id
        self.admin_email = admin_email
        self.whitelisted_environment_ips = [whitelisted_ips] if isinstance(whitelisted_ips, str) else whitelisted_ips

        # Networking - Advanced
        self.vpc_cidr = vpc_cidr if vpc_cidr else "172.22.0.0/16"
        self.private_subnets = private_subnets if private_subnets else [
            "172.22.16.0/21", "172.22.24.0/21", "172.22.32.0/21"
        ]
        self.public_subnets = public_subnets if public_subnets else [
            "172.22.0.0/24", "172.22.1.0/24", "172.22.2.0/24"
        ]
        self.az_size = az_size if az_size else 3

        # EKS - Advanced
        self.cluster_name = cluster_name if cluster_name else f"fast2dev-{customer}-eks"
        self.cluster_version = cluster_version if cluster_version else "1.32"
        self.eks_instance_types = eks_instance_types if eks_instance_types else [
            "m5.xlarge", "m6i.xlarge", "m7i.xlarge"
        ]
        self.eks_capacity_type = eks_capacity_type if eks_capacity_type else "SPOT"
        self.eks_min_size = eks_min_size if eks_min_size is not None else 6
        self.eks_max_size = eks_max_size if eks_max_size is not None else 10
        self.eks_desired_size = eks_desired_size if eks_desired_size is not None else 6
        self.eks_disk_size = eks_disk_size if eks_disk_size is not None else 100
        self.cluster_endpoint_public_access_cidrs = (
            cluster_endpoint_public_access_cidrs if cluster_endpoint_public_access_cidrs else ["0.0.0.0/0"]
        )

        # DNS delegation parent (NS records created here so the subdomain resolves)
        self.parent_dns_provider = parent_dns_provider if parent_dns_provider else "route53"
        self.parent_dns_zone_name = parent_dns_zone_name
        self.parent_dns_project_id = parent_dns_project_id

        # State management
        self.terraform_state = terraform_state if terraform_state else "local"
        self.state_bucket = state_bucket if state_bucket else "fast2dev-terraform-states"
        self.state_region = state_region if state_region else region
        self.state_dynamodb_table = state_dynamodb_table if state_dynamodb_table else "fast2dev-terraform-states"

        # Authentication
        self.aws_profile = aws_profile
        self.aws_access_key_id = aws_access_key_id
        self.aws_secret_access_key = aws_secret_access_key
        self.aws_session_token = aws_session_token
        self.assume_role_arn = assume_role_arn

        # Paths - mirror the GCP nested bi-platform layout
        self.terragrunt_dir = os.path.abspath("terraform/aws_cloud/terragrunt")
        self.backend_tf_template_path = "terraform/aws_cloud/templates/backend.tf_template"
        self.backend_tf_path = "terraform/aws_cloud/terragrunt/bi-platform/backend.tf"
        self.default_yaml_template_path = "terraform/aws_cloud/templates/defaults.yaml_template"
        self.default_yaml_path = "terraform/aws_cloud/terragrunt/defaults.yaml"
        self.env_yaml_template_path = "terraform/aws_cloud/templates/env.yaml_template"
        self.env_yaml_path = "terraform/aws_cloud/terragrunt/bi-platform/env.yaml"
        if self.deployment_environemnt == "basic":
            self.terragrunt_hcl_template_path = "terraform/aws_cloud/templates/root.hcl_basic_template"
        elif self.deployment_environemnt == "advanced":
            self.terragrunt_hcl_template_path = "terraform/aws_cloud/templates/root.hcl_advanced_template"
        else:
            raise Exception("Deployment environment is not supported")
        self.terragrunt_hcl_path = "terraform/aws_cloud/terragrunt/bi-platform/root.hcl"
        self.kubeconfig_dir = "terraform/aws_cloud/terragrunt/bi-platform/kubeconfig"
        self.kubeconfig_path = os.path.join(self.kubeconfig_dir, "kubeconfig")

    # ------------------------------------------------------------------ #
    # Template rendering
    # ------------------------------------------------------------------ #
    def render_template(self, template_path, output_path, context):
        env = Environment(autoescape=select_autoescape(enabled_extensions=("html", "htm", "xml"), default_for_string=False, default=False), loader=FileSystemLoader(os.path.dirname(template_path)))
        template = env.get_template(os.path.basename(template_path))
        output = template.render(context)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, 'w') as f:
            f.write(output)

    def render_backend_tf(self):
        context = {
            'customer': self.customer,
            'state_bucket': self.state_bucket,
            'state_region': self.state_region,
            'state_dynamodb_table': self.state_dynamodb_table,
        }
        self.render_template(self.backend_tf_template_path, self.backend_tf_path, context)

    def render_defaults_yaml(self):
        context = {
            'customer': self.customer,
            'region': self.region,
        }
        self.render_template(self.default_yaml_template_path, self.default_yaml_path, context)

    def render_env_yaml(self):
        context = {
            'environment': 'dev',
        }
        self.render_template(self.env_yaml_template_path, self.env_yaml_path, context)

    def render_terragrunt_hcl(self):
        context = {
            'customer': self.customer,
            'environment': 'dev',
            'domain_name': self.domain_name,
            'region': self.region,
            'account_id': self.account_id,
            'admin_email': self.admin_email,
            'whitelisted_ips': self.whitelisted_environment_ips,
            # Networking
            'vpc_cidr': self.vpc_cidr,
            'private_subnets': self.private_subnets,
            'public_subnets': self.public_subnets,
            'az_size': self.az_size,
            # EKS
            'cluster_name': self.cluster_name,
            'cluster_version': self.cluster_version,
            'eks_instance_types': self.eks_instance_types,
            'eks_capacity_type': self.eks_capacity_type,
            'eks_min_size': self.eks_min_size,
            'eks_max_size': self.eks_max_size,
            'eks_desired_size': self.eks_desired_size,
            'eks_disk_size': self.eks_disk_size,
            'cluster_endpoint_public_access_cidrs': self.cluster_endpoint_public_access_cidrs,
            # DNS
            'subdomain': f"{self.customer}.{self.domain_name}",
            'main_domain': self.domain_name,
            'parent_dns_provider': self.parent_dns_provider,
            'parent_dns_zone_name': self.parent_dns_zone_name,
            'parent_dns_project_id': self.parent_dns_project_id,
            # State
            'terraform_state': self.terraform_state,
            'state_bucket': self.state_bucket,
            'state_region': self.state_region,
            'state_dynamodb_table': self.state_dynamodb_table,
        }
        self.render_template(self.terragrunt_hcl_template_path, self.terragrunt_hcl_path, context)

    # ------------------------------------------------------------------ #
    # Authentication (AWS credential chain, validated with STS)
    # ------------------------------------------------------------------ #
    def _aws_env(self):
        """Build the environment dict used for every aws/terragrunt call."""
        env = os.environ.copy()
        env['AWS_REGION'] = self.region
        env['AWS_DEFAULT_REGION'] = self.region
        if self.aws_profile:
            env['AWS_PROFILE'] = self.aws_profile
        if self.aws_access_key_id and self.aws_secret_access_key:
            env['AWS_ACCESS_KEY_ID'] = self.aws_access_key_id
            env['AWS_SECRET_ACCESS_KEY'] = self.aws_secret_access_key
            # Explicit keys win over any profile pointing at other creds
            env.pop('AWS_PROFILE', None)
            if self.aws_session_token:
                env['AWS_SESSION_TOKEN'] = self.aws_session_token
        return env

    def refresh_access_token_if_needed(self):
        """No-op for AWS: the credential chain / STS handles short-lived creds.

        Kept for symmetry with GoogleCloudManager so callers can treat both
        managers the same way.
        """
        return

    def check_aws_auth(self):
        """Check that AWS credentials are usable."""
        try:
            result = subprocess.run(
                ["aws", "sts", "get-caller-identity", "--output", "json"],
                capture_output=True, text=True, check=True, env=self._aws_env()
            )
            identity = json.loads(result.stdout or "{}")
            account = identity.get("Account")
            arn = identity.get("Arn")
            if self.account_id is None and account:
                self.account_id = account
            self.logger.info(f"AWS authentication found: account={account}, arn={arn}")
            return True
        except subprocess.CalledProcessError as e:
            self.logger.error(f"aws sts get-caller-identity failed: {e.stderr}")
            return False
        except FileNotFoundError:
            self.logger.error("aws CLI not found - please install the AWS CLI v2 and configure credentials")
            return False
        except Exception as e:
            self.logger.error(f"Unexpected error checking AWS auth: {str(e)}")
            return False

    # ------------------------------------------------------------------ #
    # Command execution
    # ------------------------------------------------------------------ #
    def execute_command(self, command):
        cmd_str = ' '.join(command) if isinstance(command, list) else command

        if self.dry_run:
            self.logger.info("[DRY-RUN] Would execute: %s", cmd_str)
            print(f"[DRY-RUN] Would execute: {cmd_str}")
            return "", None

        output_file_path = f"{self.customer}_deployment.log"
        original_dir = os.getcwd()
        try:
            os.chdir(self.terragrunt_dir)
            self.logger.info("Changed directory to: %s", os.getcwd())
            self.logger.info("Executing command: %s", cmd_str)

            env = self._aws_env()

            if command[0] in ["terragrunt", "terraform"]:
                command_str = ' '.join(command)
                result = subprocess.run(command_str, env=env, check=True, capture_output=True, text=True, shell=True)
            else:
                result = subprocess.run(command, env=env, check=True, capture_output=True, text=True)

            with open(output_file_path, 'w') as f:
                f.write(result.stdout)
                f.write(result.stderr)

            return result.stdout + result.stderr, None
        except subprocess.CalledProcessError as e:
            self.logger.error("Command failed: %s", e.cmd)
            self.logger.error("Status code: %s", e.returncode)
            self.logger.error("Output: %s", e.stdout)
            self.logger.error("Error: %s", e.stderr)
            return (e.stdout or "") + (e.stderr or ""), e
        finally:
            os.chdir(original_dir)
            self.logger.info("Returned to original directory: %s", os.getcwd())

    def cleanup_terraform_states(self):
        base_dir = self.terragrunt_dir
        if not os.path.isdir(base_dir):
            return
        for root, dirs, files in os.walk(base_dir, topdown=False):
            for name in dirs:
                if name == ".terragrunt-cache":
                    full_path = os.path.join(root, name)
                    shutil.rmtree(full_path)
                    self.logger.info(f"Removed .terragrunt-cache: {full_path}")
                elif name == ".terraform":
                    terraform_dir = os.path.join(root, name)
                    customer_state_dir = os.path.join(terraform_dir, self.customer)
                    if os.path.exists(customer_state_dir):
                        self.logger.info(f"Preserving .terraform directory with state files: {terraform_dir}")
                        continue
                    else:
                        shutil.rmtree(terraform_dir)
                        self.logger.info(f"Removed .terraform directory without state files: {terraform_dir}")
            for name in files:
                if name == ".terraform.lock.hcl":
                    full_path = os.path.join(root, name)
                    os.remove(full_path)
                    self.logger.info(f"Removed .terraform.lock.hcl: {full_path}")
        self.logger.info("Cleanup completed successfully.")

    # ------------------------------------------------------------------ #
    # Kubeconfig (AWS has no terraform output stack for this)
    # ------------------------------------------------------------------ #
    def write_kubeconfig(self):
        """Generate the kubeconfig via the AWS CLI after the cluster exists."""
        if self.dry_run:
            self.logger.info("[DRY-RUN] Would run: aws eks update-kubeconfig --name %s", self.cluster_name)
            return True
        os.makedirs(self.kubeconfig_dir, exist_ok=True)
        output, exc = self.execute_command([
            "aws", "eks", "update-kubeconfig",
            "--name", self.cluster_name,
            "--region", self.region,
            "--kubeconfig", os.path.abspath(self.kubeconfig_path),
        ])
        if exc:
            self.logger.error("Failed to write kubeconfig: %s", output)
            return False
        self.logger.info("Wrote kubeconfig to %s", self.kubeconfig_path)
        return True

    # ------------------------------------------------------------------ #
    # Terragrunt deploy
    # ------------------------------------------------------------------ #
    def deploy_aws_terragrunt(self, max_retries=3):
        if self.dry_run:
            self.logger.info("[DRY-RUN] Terragrunt inputs rendered in %s; apply skipped", self.terragrunt_dir)
            print(f"[DRY-RUN] Terragrunt inputs rendered in {self.terragrunt_dir}; apply skipped")
            return {"output": "", "status": "success"}

        if not self.check_aws_auth():
            return {
                "output": "No usable AWS credentials. Configure the AWS CLI (aws configure / SSO / a profile) "
                          "or pass access keys, then retry.",
                "status": "failure",
            }

        retry_count = 0
        while True:
            try:
                self.cleanup_terraform_states()

                output_message, exc = self.execute_command([
                    "terragrunt", "apply", "--all",
                    "--parallelism=1",
                    "--non-interactive",
                    "--no-color",
                    "--log-format=json",
                    "--log-level=error"
                ])
                if exc:
                    raise exc

                # Cluster is up - produce the kubeconfig for the next phases
                self.write_kubeconfig()

                return {
                    "output": output_message,
                    "status": "success"
                }
            except Exception as e:
                retry_count += 1
                if retry_count >= max_retries:
                    return {
                        "output": str(e),
                        "status": "failure"
                    }
                self.logger.warning("Retry %s/%s after error: %s", retry_count, max_retries, e)
                time.sleep(5)
            finally:
                self.cleanup_terraform_states()

    # ------------------------------------------------------------------ #
    # Orchestration
    # ------------------------------------------------------------------ #
    def run(self):
        self.logger.info("Starting AWS infrastructure deployment for customer: %s", self.customer)
        try:
            self.logger.info("Rendering Terraform template files")
            if self.terraform_state == "remote":
                self.render_backend_tf()
            self.render_defaults_yaml()
            self.render_env_yaml()
            self.render_terragrunt_hcl()

            self.logger.info("Deploying AWS infrastructure using Terragrunt")
            result = self.deploy_aws_terragrunt()

            if result["status"] == "success":
                self.logger.info("AWS infrastructure deployment completed successfully")
                if self.metadata_collector:
                    deployment_record = {
                        "customer": self.customer,
                        "deployment_environment": self.deployment_environemnt,
                        "cloud_provider": self.cloud_provider,
                        "account_id": self.account_id,
                        "region": self.region,
                        "deploy_date": datetime.datetime.now().strftime("%Y-%m-%d"),
                        "status": "success"
                    }
                    self.metadata_collector.add_deployment_record(deployment_record)
                    self.logger.info("Deployment record added to metadata collector")
                return "AWS infrastructure deployed successfully"
            else:
                self.logger.error("AWS infrastructure deployment failed")
                return f"AWS infrastructure deployment failed: {result['output']}"
        except Exception as e:
            self.logger.error("Deployment failed: %s", str(e))
            raise

    @classmethod
    def from_cli_args(cls, args, logger=None):
        if logger:
            logger.info("Creating AmazonCloudManager instance from CLI arguments")
        return cls(
            deployment=args.deployment,
            customer=args.customer,
            domain_name=args.domain_name,
            admin_email=args.admin_email,
            whitelisted_ips=args.whitelisted_ips,
            region=args.region,
            account_id=getattr(args, 'account_id', None),
            cloud_provider=getattr(args, 'cloud_provider', 'aws'),
            vpc_cidr=getattr(args, 'vpc_cidr', None),
            cluster_name=getattr(args, 'cluster_name', None),
            cluster_version=getattr(args, 'cluster_version', None),
            eks_instance_types=getattr(args, 'eks_instance_types', None),
            eks_capacity_type=getattr(args, 'eks_capacity_type', None),
            eks_min_size=getattr(args, 'eks_min_size', None),
            eks_max_size=getattr(args, 'eks_max_size', None),
            eks_desired_size=getattr(args, 'eks_desired_size', None),
            eks_disk_size=getattr(args, 'eks_disk_size', None),
            parent_dns_provider=getattr(args, 'parent_dns_provider', None),
            parent_dns_zone_name=getattr(args, 'parent_dns_zone_name', None),
            parent_dns_project_id=getattr(args, 'parent_dns_project_id', None),
            terraform_state=getattr(args, 'terraform_state', None),
            state_bucket=getattr(args, 'state_bucket', None),
            state_region=getattr(args, 'state_region', None),
            state_dynamodb_table=getattr(args, 'state_dynamodb_table', None),
            aws_profile=getattr(args, 'aws_profile', None),
            aws_access_key_id=getattr(args, 'aws_access_key_id', None),
            aws_secret_access_key=getattr(args, 'aws_secret_access_key', None),
            aws_session_token=getattr(args, 'aws_session_token', None),
            assume_role_arn=getattr(args, 'assume_role_arn', None),
            metadata_collector=getattr(args, 'metadata_collector', None),
            logger=logger,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="AWS Infrastructure Deployment Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('--debug', action='store_true', help='Enable debug logging')
    args, _ = parser.parse_known_args()

    logger = setup_logging(debug=args.debug)
    logger.info("Starting AWS deployment script")

    required_args = parser.add_argument_group('required core arguments')
    required_args.add_argument('--deployment', required=True, choices=['basic', 'advanced'],
                               help='Deployment environment (basic or advanced)')
    required_args.add_argument('--customer', required=True,
                               help='Customer tenant name (lowercase letters, numbers, and hyphens only)')
    required_args.add_argument('--domain_name', required=True,
                               help='Domain name for the customer (e.g., fast2.dev)')
    required_args.add_argument('--admin_email', required=True, help='Admin email address')
    required_args.add_argument('--whitelisted_ips', required=True,
                               help='Comma-separated list of whitelisted IP addresses')
    required_args.add_argument('--region', required=True, help='AWS region for deployment')

    optional_args = parser.add_argument_group('optional arguments')
    optional_args.add_argument('--account_id', help='AWS account ID (auto-detected from STS if omitted)')
    optional_args.add_argument('--cloud_provider', default='aws', help='Cloud provider (default: aws)')
    optional_args.add_argument('--vpc_cidr', help='CIDR block for the VPC')
    optional_args.add_argument('--cluster_name', help='EKS cluster name (default: fast2dev-{customer}-eks)')
    optional_args.add_argument('--cluster_version', help='Kubernetes version (default: 1.32)')
    optional_args.add_argument('--eks_capacity_type', choices=['SPOT', 'ON_DEMAND'],
                               help='EKS node capacity type (default: SPOT)')
    optional_args.add_argument('--eks_min_size', type=int, help='Minimum node count')
    optional_args.add_argument('--eks_max_size', type=int, help='Maximum node count')
    optional_args.add_argument('--eks_desired_size', type=int, help='Desired node count')
    optional_args.add_argument('--eks_disk_size', type=int, help='Node disk size (GiB)')
    optional_args.add_argument('--parent_dns_provider', choices=['route53', 'cloud_dns', 'cloudflare', 'manual'],
                               help='Where the NS delegation records are created for the subdomain')
    optional_args.add_argument('--parent_dns_zone_name', help='Parent DNS zone name (for delegation)')
    optional_args.add_argument('--parent_dns_project_id', help='Parent DNS project id (GCP Cloud DNS delegation only)')
    optional_args.add_argument('--terraform_state', choices=['local', 'remote'], default='local',
                               help='Terraform state backend type (default: local)')
    optional_args.add_argument('--state_bucket', help='S3 bucket for remote state')
    optional_args.add_argument('--state_region', help='Region of the S3 state bucket')
    optional_args.add_argument('--state_dynamodb_table', help='DynamoDB table for state locking')

    auth_args = parser.add_argument_group('authentication')
    auth_args.add_argument('--aws_profile', help='Named AWS profile to use')
    auth_args.add_argument('--aws_access_key_id', help='AWS access key id (use with --aws_secret_access_key)')
    auth_args.add_argument('--aws_secret_access_key', help='AWS secret access key')
    auth_args.add_argument('--aws_session_token', help='AWS session token (for temporary credentials)')
    auth_args.add_argument('--assume_role_arn', help='IAM role ARN to assume for deployment')

    metadata_args = parser.add_argument_group('metadata')
    metadata_args.add_argument('--metadata_file', default='deployment_metadata.json',
                               help='Path to metadata file (default: deployment_metadata.json)')
    metadata_args.add_argument('--skip_metadata', action='store_true',
                               help='Skip metadata collection (for CLI usage)')

    args = parser.parse_args()

    try:
        logger.info("Deploying AWS infrastructure for customer: %s", args.customer)
        logger.info("Deployment environment: %s", args.deployment)

        class SimpleMetadataCollector:
            def __init__(self, metadata_file):
                self.metadata_file = metadata_file
                self.deployment_records = []
                if os.path.exists(metadata_file):
                    try:
                        with open(metadata_file, 'r') as f:
                            self.deployment_records = json.load(f)
                            logger.info("Loaded %s existing deployment records", len(self.deployment_records))
                    except json.JSONDecodeError:
                        logger.warning("Could not parse %s, starting with empty records", metadata_file)
                        self.deployment_records = []
                else:
                    logger.info("Metadata file %s not found, will create new file", metadata_file)

            def add_deployment_record(self, record):
                self.deployment_records.append(record)
                try:
                    os.makedirs(os.path.dirname(os.path.abspath(self.metadata_file)), exist_ok=True)
                    with open(self.metadata_file, 'w') as f:
                        json.dump(self.deployment_records, f, indent=2)
                    logger.info("Deployment record added to %s", self.metadata_file)
                except Exception as e:
                    logger.error("Failed to write metadata to %s: %s", self.metadata_file, str(e))

        if args.skip_metadata:
            logger.info("Metadata collection is disabled")

            class DummyMetadataCollector:
                def add_deployment_record(self, record):
                    logger.info("Metadata collection skipped")
            metadata_collector = DummyMetadataCollector()
        else:
            logger.info("Using metadata file: %s", args.metadata_file)
            metadata_collector = SimpleMetadataCollector(args.metadata_file)

        args.metadata_collector = metadata_collector

        logger.info("Creating AmazonCloudManager instance")
        deployer = AmazonCloudManager.from_cli_args(args)

        logger.info("Starting deployment process")
        result = deployer.run()

        logger.info("Execution Result: %s", str(result))
        print("Execution Result:")
        print(result)

    except FileNotFoundError as e:
        logger.error("File not found error: %s", str(e))
        print(f"File not found error: {str(e)}")
        sys.exit(1)
    except ValueError as e:
        logger.error("Invalid value error: %s", str(e))
        print(f"Invalid value error: {str(e)}")
        sys.exit(1)
    except subprocess.CalledProcessError as e:
        logger.error("Command execution failed: %s", str(e))
        print(f"Command execution failed: {str(e)}")
        sys.exit(1)
    except Exception as e:
        logger.error("An unexpected error occurred: %s", str(e), exc_info=True)
        print(f"An unexpected error occurred: {str(e)}")
        sys.exit(1)
    finally:
        logger.info("AWS deployment script completed")
