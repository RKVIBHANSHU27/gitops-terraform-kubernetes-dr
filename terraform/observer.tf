# Measurement host kept outside the Kubernetes cluster and node replacement trials.
variable "observer_instance_type" {
  description = "EC2 size for the write logger and recovery observer"
  type        = string
  default     = "t3.small"
}

resource "aws_security_group" "observer" {
  name   = "${var.project_name}-observer"
  vpc_id = data.aws_vpc.default.id

  # Administration through EC2 Instance Connect in the AWS console.
  ingress {
    from_port       = 22
    to_port         = 22
    protocol        = "tcp"
    prefix_list_ids = [data.aws_ec2_managed_prefix_list.browser_ssh.id]
  }

  # Laptop SSH access for the Grafana tunnel.
  ingress {
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = ["var.application_client_cidr"]
  }

  # Application probes, AWS APIs, Git and installation downloads.
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name    = "${var.project_name}-observer"
    Project = var.project_name
  }
}

resource "aws_iam_role" "observer" {
  name = "${var.project_name}-observer-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "observer" {
  name = "${var.project_name}-observer-access"
  role = aws_iam_role.observer.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "s3:GetBucketLocation"
        Resource = aws_s3_bucket.backups.arn
      },
      {
        Effect   = "Allow"
        Action   = "s3:ListBucket"
        Resource = aws_s3_bucket.backups.arn
        Condition = {
          StringLike = { "s3:prefix" = ["backups", "backups/*"] }
        }
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:GetObjectVersion"]
        Resource = "${aws_s3_bucket.backups.arn}/backups/*"
      },
      {
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = "${aws_s3_bucket.backups.arn}/backups/observer/*"
      },
      {
        # Used to discover the worker's private IP after replacement.
        Effect   = "Allow"
        Action   = "ec2:DescribeInstances"
        Resource = "*"
        Condition = {
          StringEquals = { "aws:RequestedRegion" = "eu-west-1" }
        }
      }
    ]
  })
}

resource "aws_iam_instance_profile" "observer" {
  name = "${var.project_name}-observer-profile"
  role = aws_iam_role.observer.name
}

resource "aws_instance" "observer" {
  ami                         = var.ubuntu_ami_id
  instance_type               = var.observer_instance_type
  iam_instance_profile        = aws_iam_instance_profile.observer.name
  subnet_id                   = sort(data.aws_subnets.default.ids)[0]
  associate_public_ip_address = true
  vpc_security_group_ids      = [aws_security_group.observer.id]

  root_block_device {
    volume_size = 20
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required"
  }

  credit_specification {
    cpu_credits = "standard"
  }

  tags = {
    Name    = "${var.project_name}-observer"
    Project = var.project_name
  }
}

output "observer_instance_id" {
  description = "EC2 instance running the experiment tools"
  value       = aws_instance.observer.id
}

output "observer_public_ip" {
  description = "Observer address for browser SSH"
  value       = aws_instance.observer.public_ip
}

output "observer_private_ip" {
  description = "Observer address inside the AWS network"
  value       = aws_instance.observer.private_ip
}
