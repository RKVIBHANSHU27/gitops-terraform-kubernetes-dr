# Look up the existing AWS network.
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }

  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

# Find AWS's browser SSH addresses.
data "aws_ec2_managed_prefix_list" "browser_ssh" {
  name = "com.amazonaws.eu-west-1.ec2-instance-connect"
}

# Firewall shared by the server and worker.
resource "aws_security_group" "server" {
  name   = "${var.project_name}-server"
  vpc_id = data.aws_vpc.default.id

  # SSH from AWS's browser connection service.
  ingress {
    from_port       = 22
    to_port         = 22
    protocol        = "tcp"
    prefix_list_ids = [data.aws_ec2_managed_prefix_list.browser_ssh.id]
  }

  # Kubernetes API between instances in this security group.
  ingress {
    from_port = 6443
    to_port   = 6443
    protocol  = "tcp"
    self      = true
  }

  # Flannel pod networking between nodes.
  ingress {
    from_port = 8472
    to_port   = 8472
    protocol  = "udp"
    self      = true
  }

  # Kubelet metrics between nodes.
  ingress {
    from_port = 10250
    to_port   = 10250
    protocol  = "tcp"
    self      = true
  }

  # Application access from the experiment laptop.
  ingress {
    from_port   = 30080
    to_port     = 30080
    protocol    = "tcp"
    cidr_blocks = [var.application_client_cidr]
  }


  # Application access from the independent experiment observer.
  ingress {
    from_port       = 30080
    to_port         = 30080
    protocol        = "tcp"
    security_groups = [aws_security_group.observer.id]
  }

  # Node metrics from the independent observer.
  ingress {
    from_port       = 9100
    to_port         = 9100
    protocol        = "tcp"
    security_groups = [aws_security_group.observer.id]
  }

  # Outbound access for downloads and updates.
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name    = "${var.project_name}-server"
    Project = var.project_name
  }
}

# Existing EC2 server, using the pinned Ubuntu image.
resource "aws_instance" "server" {
  ami                         = var.ubuntu_ami_id
  instance_type               = var.instance_type
  iam_instance_profile        = aws_iam_instance_profile.backup.name
  subnet_id                   = sort(data.aws_subnets.default.ids)[0]
  associate_public_ip_address = true
  vpc_security_group_ids      = [aws_security_group.server.id]

  root_block_device {
    volume_size = 20
    volume_type = "gp3"
    encrypted   = true
  }

  metadata_options {
    http_tokens = "required"
  }

  tags = {
    Name    = "${var.project_name}-k3s"
    Project = var.project_name
  }
}
