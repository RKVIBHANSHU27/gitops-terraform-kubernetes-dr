# AWS Infrastructure

Terraform provisions the AWS resources for both the recovery approaches: a k3s
server, a worker, an independent observer, an S3 backup bucket, security groups
and IAM roles. Kubernetes installation, deployment of application and restoring databases are handled by separate scripts.

## Resources

| Resource | Configuration | Purpose |
| --- | --- | --- |
| Server | `c7i-flex.large`, 60 GiB encrypted gp3 | Kubernetes control plane |
| Worker | `t3.small` (standard CPU credits), 20 GiB encrypted gp3 | Application workload |
| Observer | `t3.small` (standard CPU credits), 20 GiB encrypted gp3 | Workload, recovery observation and monitoring |
| S3 bucket | Versioning, AES-256 encryption, public access blocked, `force_destroy = false` | Backups and recovery inputs |

All instances require IMDSv2 and use the default VPC in `eu-west-1`. Permissions
will be granted through IAM instance profiles such as the server and worker can read and
write `backups/*`, the observer can read `backups/*`, write `backups/observer/*`
and discover EC2 instances.

## Requirements

- Terraform `>= 1.6.0, < 2.0.0` and AWS provider `~> 6.0`
- AWS CLI with an authenticated profile named `thesis-dr`
- An existing default VPC in `eu-west-1`

## Inputs

| Variable | Default | Description |
| --- | --- | --- |
| `project_name` | `thesis-dr` | Resource names and tags |
| `instance_type` | `c7i-flex.large` | Server instance type |
| `worker_instance_type` | `t3.small` | Worker instance type |
| `observer_instance_type` | `t3.small` | Observer instance type |
| `ubuntu_ami_id` | `ami-00bf3d24573e7276a` | Pinned Ubuntu AMI |
| `application_client_cidr` | Required | Laptop public IPv4 address with `/32` |


## Before reproducing

- The S3 bucket name in `backup.tf` contains an account-specific suffix, use a
  bucket name available in your account.
- Set `application_client_cidr` to your laptop's public IPv4 address with `/32`,
  in a local `terraform.tfvars` file (excluded from Git) or with
  `TF_VAR_application_client_cidr`. It controls access to the application port
  and to observer SSH.

## Usage

From the repository root in PowerShell:

```powershell
Set-Location .\terraform
aws sts get-caller-identity --profile thesis-dr
terraform init
terraform plan -out=infra.tfplan
terraform apply infra.tfplan
terraform output
```

Review the plan before applying it. These commands provision infrastructure only,
they do not install k3s, deploy the application or restore data.

## Network access

| Destination | Port | Allowed source |
| --- | --- | --- |
| Cluster and observer SSH | TCP 22 | EC2 Instance Connect (observer also laptop `/32`) |
| Kubernetes API, Flannel, kubelet | TCP 6443, UDP 8472, TCP 10250 | Cluster security group |
| Application NodePort | TCP 30080 | Laptop `/32` and observer |
| Node Exporter | TCP 9100 | Observer |

## State and teardown

There no remote backend is configured, so state is kept locally and excluded from Git.
The bucket cannot be deleted while it holds objects (`force_destroy = false`);
empty it, including all object versions, before running `terraform destroy`.
