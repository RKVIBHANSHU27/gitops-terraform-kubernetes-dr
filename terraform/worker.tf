# Create the worker in the same subnet as the server.
resource "aws_instance" "worker" {
  ami           = var.ubuntu_ami_id
  instance_type = var.worker_instance_type
  # The replacement worker reads its encrypted join token and repo archive from S3.
  iam_instance_profile        = aws_iam_instance_profile.backup.name
  subnet_id                   = aws_instance.server.subnet_id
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

  credit_specification {
    cpu_credits = "standard"
  }

  tags = {
    Name    = "${var.project_name}-k3s-worker"
    Project = var.project_name
  }
}
