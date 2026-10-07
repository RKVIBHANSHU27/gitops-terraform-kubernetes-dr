output "instance_id" {
  description = "EC2 instance ID"
  value       = aws_instance.server.id
}

output "public_ip" {
  description = "EC2 public IP address"
  value       = aws_instance.server.public_ip
}

output "server_private_ip" {
  description = "Private server address for the worker connection"
  value       = aws_instance.server.private_ip
}

output "worker_instance_id" {
  description = "EC2 worker instance ID"
  value       = aws_instance.worker.id
}

output "worker_public_ip" {
  description = "Worker address for browser SSH"
  value       = aws_instance.worker.public_ip
}

output "worker_private_ip" {
  description = "Worker address inside the AWS network"
  value       = aws_instance.worker.private_ip
}