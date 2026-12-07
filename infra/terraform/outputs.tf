output "public_ip" {
  value = aws_eip.app.public_ip
}

output "api_url" {
  value = "http://${aws_eip.app.public_ip}:8000"
}

output "ssm_session_command" {
  value = "aws ssm start-session --target ${aws_instance.app.id} --region ${var.region}"
}
