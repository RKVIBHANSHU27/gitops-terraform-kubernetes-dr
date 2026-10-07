# Store database backups outside the Kubernetes nodes.
resource "aws_s3_bucket" "backups" {
  bucket        = "${var.project_name}-backups-853377042744-eu-west-1"
  force_destroy = false

  tags = {
    Name    = "${var.project_name}-backups"
    Project = var.project_name
  }
}

# Block all public access.
resource "aws_s3_bucket_public_access_block" "backups" {
  bucket = aws_s3_bucket.backups.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Preserve previous versions if a backup is overwritten.
resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id

  versioning_configuration {
    status = "Enabled"
  }
}

# Encrypt stored backups using S3-managed keys.
resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

output "backup_bucket_name" {
  description = "S3 bucket for application database backups"
  value       = aws_s3_bucket.backups.id
}