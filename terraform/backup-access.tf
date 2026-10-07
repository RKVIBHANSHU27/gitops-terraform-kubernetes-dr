# Allow EC2 to use this role.
resource "aws_iam_role" "backup" {
  name = "${var.project_name}-backup-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# Allow listing the backup bucket and uploading/downloading backups.
resource "aws_iam_role_policy" "backup" {
  name = "${var.project_name}-backup-access"
  role = aws_iam_role.backup.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "s3:ListBucket",
          "s3:GetBucketLocation"
        ]
        Resource = aws_s3_bucket.backups.arn
      },
      {
        Effect = "Allow"
        Action = [
          "s3:PutObject",
          "s3:GetObject",
          "s3:GetObjectVersion"
        ]
        Resource = "${aws_s3_bucket.backups.arn}/backups/*"
      }
    ]
  })
}

# Connect the role to an EC2 instance.
resource "aws_iam_instance_profile" "backup" {
  name = "${var.project_name}-backup-profile"
  role = aws_iam_role.backup.name
}