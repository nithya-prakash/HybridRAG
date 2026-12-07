variable "region" {
  description = "AWS region."
  type        = string
  default     = "eu-central-1"
}

variable "name" {
  description = "Prefix for resource names."
  type        = string
  default     = "hybridrag"
}

variable "instance_type" {
  description = "EC2 size. Postgres, Qdrant and the API with its two small models fit in 4 GB when answers come from a hosted LLM (Groq). m7i-flex.large (8 GB) is on the free-plan eligible list for accounts created after 2025-07-15."
  type        = string
  default     = "m7i-flex.large"
}

variable "root_volume_gb" {
  description = "Root EBS volume size (holds Postgres, Qdrant and Ollama volumes)."
  type        = number
  default     = 40
}

variable "allowed_cidrs" {
  description = "CIDR blocks allowed to reach the API (8000). The API has no login, so keep this to your own IP."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "repo_url" {
  description = "Git URL cloned onto the instance."
  type        = string
  default     = "https://github.com/nithya-prakash/HybridRAG.git"
}

variable "repo_ref" {
  description = "Branch or tag to deploy."
  type        = string
  default     = "main"
}

variable "env_parameter_name" {
  description = "SSM Parameter Store SecureString holding the app's .env file. Created by hand (see README) so secrets never enter Terraform state."
  type        = string
  default     = "/hybridrag/prod/env"
}

variable "monthly_budget_usd" {
  description = "Budget alert threshold in USD."
  type        = number
  default     = 30
}

variable "budget_alert_email" {
  description = "Email that receives budget alerts."
  type        = string
}
